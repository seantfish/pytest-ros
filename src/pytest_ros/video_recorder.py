from __future__ import annotations

import cv2
import logging
import numpy as np
import os
import threading

from pytest_ros import RCLPY_AVAILABLE
if RCLPY_AVAILABLE:
    from rclpy.node import Node
    from sensor_msgs.msg import Image

logger = logging.getLogger(__name__)


class VideoWriterError(RuntimeError):
    """Raised when the MP4 file cannot be opened for writing."""


class VideoRecorder:
    """
    This utility enables direct recording of ROS image topics to MP4 files for assessment purposes.
    It is not intended for logging but rather for quick visual verification of test runs.
    
    Subscribes to a ROS image topic and writes frames to an MP4 file.

    Usage::
        recorder = VideoRecorder(node, CAMERA_TOPIC, "/tmp/sim_logs/run.mp4")
        recorder.start()
        # ... run test ...
        recorder.stop()   # flushes and closes the file

    or::
        with VideoRecorder(node, CAMERA_TOPIC, "/tmp/sim_logs/run.mp4"):
            ...  # run test

    The caller owns ``node`` and must keep it spinning, for example with
    ``ros_monitor.node``. The recorder only creates and destroys its own
    subscription and video file. It never spins, destroys, or shuts down
    the node or its ROS context.

    Lifecycle: a recorder records once. ``start()`` raises ``RuntimeError``
    if it was already called or the recorder was stopped. ``start()`` and
    ``stop()`` may be called from different threads; they run one at a time. ``stop()`` unsubscribes and closes the file;
    calling it again does nothing.

    Errors: ``start()`` raises ``VideoWriterError`` if the output directory
    does not exist. If the writer cannot be opened when the first frame
    arrives, or writing a frame fails, the error is logged, later frames are
    ignored, and ``stop()`` raises a ``VideoWriterError``. Writer errors never
    propagate into the caller's executor. ``stop()`` always attempts both
    cleanup steps and reports every failure; see ``stop()``. When used as a
    context manager and the body raises, a cleanup failure is logged and
    added as a note to the body's exception instead of replacing it.

    Frame size: the first frame sets the video size. Frames with a different
    size are dropped with a warning and counted in ``dropped_frames``.
    """

    def __init__(
            self, 
            node, 
            topic: str, 
            output_path: str, 
            fps: int = 12
        ):
        if isinstance(node, str):
            raise TypeError(
                "VideoRecorder needs a spinning rclpy node, not a node name; "
                "pass one such as ros_monitor.node"
            )
        self._node = node
        self._output_path = output_path
        self._fps = fps
        self._writer: cv2.VideoWriter | None = None
        self._frame_size: tuple[int, int] | None = None
        self._error: VideoWriterError | None = None
        self._dropped_frames = 0
        # _lock guards the writer and is shared with image callbacks.
        # _lifecycle_lock serializes start() and stop(); callbacks never take it.
        # Order when both are held: _lifecycle_lock, then _lock.
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._sub = None
        self._topic = topic
        self._started = False
        self._stopped = False

    @property
    def error(self) -> "VideoWriterError | None":
        """The writer error, if opening the video file failed."""
        return self._error

    @property
    def dropped_frames(self) -> int:
        """Number of frames dropped because their size differed from the first frame."""
        return self._dropped_frames

    def __enter__(self) -> "VideoRecorder":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.stop()
            return
        # Keep the body's exception; attach the cleanup failure as a note.
        try:
            self.stop()
        except Exception as cleanup_exc:
            logger.error(f"[VIDEO] stop() failed while handling another exception: {cleanup_exc!r}")
            exc.add_note(f"VideoRecorder.stop() also failed: {cleanup_exc!r}")

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._started or self._stopped:
                raise RuntimeError("VideoRecorder.start() can only be called once")
            directory = os.path.dirname(os.path.abspath(self._output_path))
            if not os.path.isdir(directory):
                raise VideoWriterError(
                    f"Cannot record to {self._output_path}: directory {directory} does not exist"
                )
            self._sub = self._node.create_subscription(
                Image,
                self._topic,
                self._on_image,
                10,
            )
            self._started = True
        logger.info(f"[VIDEO] Recording {self._topic} → {self._output_path}")

    def stop(self) -> None:
        """Unsubscribe and close the file. Later calls do nothing.

        Both steps always run. Failures are collected in order: a writer
        error from recording, then the unsubscribe error, then the error from
        closing the file. One failure is raised as is; several are raised
        together as an ``ExceptionGroup``. A ``stop()`` that overlaps
        ``start()`` waits for it to finish.
        """
        with self._lifecycle_lock:
            if self._stopped:
                return
            with self._lock:
                self._stopped = True
                writer, self._writer = self._writer, None
            errors: list[Exception] = []
            if self._error is not None:
                errors.append(self._error)
            sub, self._sub = self._sub, None
            if sub is not None:
                try:
                    self._node.destroy_subscription(sub)
                except Exception as exc:
                    errors.append(exc)
            if writer is not None:
                try:
                    writer.release()
                    logger.info(f"[VIDEO] Saved {self._output_path}")
                except Exception as exc:
                    close_error = VideoWriterError(
                        f"Could not close video file {self._output_path}: {exc}"
                    )
                    close_error.__cause__ = exc
                    errors.append(close_error)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise ExceptionGroup("VideoRecorder.stop() failed", errors)

    def _on_image(self, msg: Image) -> None:
        """Convert a sensor_msgs/Image to BGR and append to the video file."""
        try:
            frame = self._decode(msg)
        except Exception as exc:
            logger.warning(f"[VIDEO] Frame decode error: {exc}")
            return
        h, w = frame.shape[:2]

        with self._lock:
            if self._stopped or self._error is not None:
                return
            if self._writer is None:
                self._writer = self._open_writer(w, h)
                if self._writer is None:
                    return
                self._frame_size = (w, h)
            elif (w, h) != self._frame_size:
                self._dropped_frames += 1
                logger.warning(
                    f"[VIDEO] Dropping {w}x{h} frame; recording size is "
                    f"{self._frame_size[0]}x{self._frame_size[1]}"
                )
                return
            try:
                self._writer.write(frame)
            except Exception as exc:
                self._fail(f"Could not write a frame to {self._output_path}: {exc}", exc)

    def _open_writer(self, w: int, h: int) -> "cv2.VideoWriter | None":
        """Open the writer, or record a VideoWriterError and return None. Caller holds _lock."""
        details = f"(codec mp4v, {w}x{h} at {self._fps} fps)"
        try:
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(self._output_path, fourcc, self._fps, (w, h))
            opened = writer.isOpened()
        except Exception as exc:
            self._fail(f"Could not open video writer for {self._output_path} {details}: {exc}", exc)
            return None
        if not opened:
            self._fail(f"Could not open video writer for {self._output_path} {details}")
            try:
                writer.release()
            except Exception as exc:
                self._error.add_note(f"Releasing the unopened writer also failed: {exc}")
            return None
        return writer

    def _fail(self, message: str, cause: "BaseException | None" = None) -> None:
        """Record a writer error for stop() to raise; later frames are ignored. Caller holds _lock."""
        self._error = VideoWriterError(message)
        self._error.__cause__ = cause
        logger.error(f"[VIDEO] {message}")

    @staticmethod
    def _decode(msg: Image) -> np.ndarray:
        """Return a BGR uint8 ndarray from a sensor_msgs/Image."""
        enc = msg.encoding.lower()
        if enc in ("rgb8", "bgr8"):
            bytes_per_pixel = 3
        elif enc == "rgba8":
            bytes_per_pixel = 4
        elif enc == "mono8":
            bytes_per_pixel = 1
        elif enc in ("16uc1", "mono16"):
            bytes_per_pixel = 2
        else:
            raise ValueError(f"Unsupported encoding: {msg.encoding}")

        height, width, step = msg.height, msg.width, msg.step
        if height <= 0 or width <= 0:
            raise ValueError(f"Image dimensions must be positive: {width}x{height}")
        row_bytes = width * bytes_per_pixel
        if step < row_bytes:
            raise ValueError(f"Image step {step} is smaller than the pixel row ({row_bytes} bytes)")
        data = np.frombuffer(msg.data, dtype=np.uint8)
        expected_size = height * step
        if data.size != expected_size:
            raise ValueError(f"Image buffer size is {data.size} bytes, expected {expected_size}")

        rows = data.reshape(height, step)[:, :row_bytes]
        if enc in ("16uc1", "mono16"):
            dtype = ">u2" if msg.is_bigendian else "<u2"
            gray = rows.view(dtype).reshape(height, width)
            return cv2.cvtColor((gray >> 8).astype(np.uint8), cv2.COLOR_GRAY2BGR)
        frame = rows.reshape(height, width, bytes_per_pixel)
        if enc == "rgb8":
            return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
        if enc == "rgba8":
            return cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)
        if enc == "mono8":
            return cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
        return frame
