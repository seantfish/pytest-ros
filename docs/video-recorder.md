# VideoRecorder

`VideoRecorder` writes a `sensor_msgs/Image` topic to an MP4 file.

Pass it a node that is already spinning, such as `ros_monitor.node`. The recorder never spins, destroys, or shuts down that node or its ROS context. Passing a node name instead of a node raises `TypeError`. The output directory must already exist; `start()` raises `VideoWriterError` if it does not.

```python
from pytest_ros.video_recorder import VideoRecorder


def test_camera(ros_monitor, tmp_path):
    with VideoRecorder(ros_monitor.node, "/camera/image_raw", str(tmp_path / "camera.mp4")):
        ...  # exercise the system and assert
```

The `with` block calls `start()` on entry and `stop()` on exit, which unsubscribes and closes the file. If the body raises, an error from `stop()` is logged and added as a note to the body's exception instead of replacing it. You can also call `start()` and `stop()` yourself.

The file is created when the first frame arrives, so no file is created if no frame is received. If the writer cannot be opened at that point (for example, the `mp4v` codec is unavailable), or writing a frame fails, the error is logged, later frames are ignored, and `stop()` raises `VideoWriterError`. The first frame sets the video size; later frames with a different size are dropped with a warning and counted in `recorder.dropped_frames`.

Each recorder records once. Calling `start()` a second time, or after `stop()`, raises `RuntimeError`. `start()` and `stop()` can be called from different threads; a `stop()` that overlaps `start()` waits for it and then removes the subscription. `stop()` always tries both to unsubscribe and to close the file. If one step fails it raises that error; if several things failed (including a writer error from recording) it raises them together in an `ExceptionGroup`. Calling `stop()` again does nothing.
