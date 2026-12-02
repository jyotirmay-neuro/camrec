"""Camera model library (plan §5.3, design docs/design/camera_model_library.md).

Descriptors (`camdesc/1` TOML) say what a camera model is and how to drive it; `match` picks one for a connected
camera; `probe` reads what the camera reports; `qualify` runs the test batteries that make a descriptor L3.
"""

from camrec.drivers.base import DeviceInfo
from camrec.errors import AmbiguousMatch
from camrec.models.library import Library, builtin_ids, builtin_path, load, user_models_dir, validate
from camrec.models.match import Match, match, provisional
from camrec.models.probe import Conflict, ProbeResult, probe
from camrec.models.qualify import Qualification, qualify
from camrec.models.schema import Descriptor, Issue, dump, dumps, loads
from camrec.models.userlib import UserLibrary

__all__ = ["AmbiguousMatch", "Conflict", "Descriptor", "DeviceInfo", "Issue", "Library", "Match", "ProbeResult",
           "Qualification", "UserLibrary", "builtin_ids", "builtin_path", "dump", "dumps", "load", "loads", "match",
           "probe", "provisional", "qualify", "user_models_dir", "validate"]
