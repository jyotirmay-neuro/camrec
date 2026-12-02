"""camrec: behaviour-video recorder for machine-vision cameras.

Every frame is written RAW first and verified after encoding before its RAW is deleted; every loss is
counted with its cause; timing comes from the camera's own clock.

The version is bumped only when the project owner asks for it.
"""

__version__ = "0.1"
