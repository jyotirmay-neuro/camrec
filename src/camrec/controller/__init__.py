"""The Controller API (docs/testing/ACCEPTANCE_CONTRACT.md §3): sessions, cameras, recordings, decisions.

GUI-free by design: importing this package never imports tkinter or Qt.
"""

from camrec.controller.camera_session import CameraSession, Recording, RecordingConfig
from camrec.controller.controller import Controller
from camrec.controller.decisions import Decision, DecisionQueue
from camrec.controller.group import Group
from camrec.controller.results import RecordingResult
from camrec.controller.session import AvailableCamera, Session

CameraHandle = CameraSession        # the contract's name for a camera in a session

__all__ = ["AvailableCamera", "CameraHandle", "CameraSession", "Controller", "Decision", "DecisionQueue", "Group",
           "Recording", "RecordingConfig", "RecordingResult", "Session"]
