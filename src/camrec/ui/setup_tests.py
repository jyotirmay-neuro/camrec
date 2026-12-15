"""Check a sync group's setup before starting it, and test the SyncLink board connection."""

from __future__ import annotations

from PySide6.QtWidgets import QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from camrec.ui.workers import run_task


def group_problems(controller, record_view) -> tuple[list[str], list[str]]:
    """(problems that block the group, notes) for the cameras ticked 'Record in sync group'."""
    from camrec.errors import CamrecError
    from camrec.sync.device import SerialGroupDevice, find

    problems: list[str] = []
    notes: list[str] = []
    tiles = [t for t in record_view.tiles if t.group_member.isChecked()]
    if not tiles:
        return ["Tick 'Record in sync group' on the Record tab for each camera in the group."], notes
    for tile in tiles:
        serial = tile.info.serial
        if not tile.subject.text().strip():
            problems.append(f"Camera {serial}: enter a subject ID on the Record tab.")
        trigger, exposure = tile.pending_roles.get("trigger_in"), tile.pending_roles.get("exposure_out")
        if not trigger:
            problems.append(f"Camera {serial}: choose its 'Trigger In' line below (the input wired to the "
                            "SyncLink trigger output).")
        if not exposure:
            problems.append(f"Camera {serial}: choose its 'Exposure Out' line below (the output wired to its "
                            "SyncLink feedback pin).")
        if tile.pending_settings.get("rotate_every", "off") != "off":
            notes.append(f"Camera {serial}: 'rotate_every' is ignored in a sync group (one file per camera).")
        if trigger and exposure and trigger == exposure:
            problems.append(f"Camera {serial}: 'Trigger In' and 'Exposure Out' must be different lines.")
    url = record_view.group_device.text().strip()
    if not url:
        problems.append("Choose the SyncLink board: Record tab → Sync device → 'Set up...'.")
        return problems, notes
    try:
        device = find(url)
    except CamrecError as exc:
        problems.append(f"Sync device setting is not valid: {exc}. Click 'Set up...' to fix it.")
        return problems, notes
    if device is None:
        problems.append("The sync device is not recognised. Click 'Set up...' and choose the board's USB port.")
        return problems, notes
    rate = record_view.group_rate.value()
    max_rate = 500 if getattr(device, "board", "") == "rp2040" else 200
    if not (4 if isinstance(device, SerialGroupDevice) else 0) < rate <= max_rate:
        problems.append(f"Group frame rate must be between 4 and {max_rate} Hz for this board.")
    from camrec.controller.camera_session import check_roles
    from camrec.errors import ProfileError

    for tile in tiles:
        try:
            match = controller.match_descriptor(tile.info)
        except Exception as exc:  # noqa: BLE001 - shown as a problem, not raised
            problems.append(f"Camera {tile.info.serial}: model could not be identified: {exc}")
            continue
        level = match.level("sync")
        unqualified = (f"Camera {tile.info.serial} ({tile.info.model}) is not yet qualified for synchronized "
                       f"recording (sync level {level}). camrec refuses sync groups with unqualified cameras so "
                       "that no unverified data is labelled synchronized. Ask the person responsible for the "
                       "rig to run the hardware validation (docs/HARDWARE_VALIDATION.md); until then record "
                       "these cameras independently.")
        roles = {k: v for k, v in tile.pending_roles.items() if v}
        if roles:
            try:
                check_roles(controller, tile.info, match, roles)
            except ProfileError as exc:
                problems.append(unqualified if "need L3 qualification" in str(exc)
                                else f"Camera {tile.info.serial}: {exc}")
                continue
        if isinstance(device, SerialGroupDevice):
            if tile.info.serial not in device.feedback_pins:
                problems.append(f"Camera {tile.info.serial} has no feedback pin on the sync device: click "
                                "'Set up...' again (it lists every group camera).")
            if level not in ("L3", "L4") or not isinstance(
                    match.descriptor.get("counters.first_value_after_reset"), int):
                if unqualified not in problems:
                    problems.append(unqualified)
    if not isinstance(device, SerialGroupDevice):
        notes.append("Simulated sync device: wiring and timing are not physically tested.")
    return problems, notes


class SetupTestsView(QGroupBox):
    def __init__(self, controller, record_view, parent=None):
        super().__init__("Sync group checks", parent)
        self.controller = controller
        self.record_view = record_view
        self._task = None
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.check_button = QPushButton("Check group setup", self)
        self.check_button.setObjectName("checkGroupSetup")
        self.check_button.setToolTip("Check subjects, line roles, the sync device and camera qualification")
        self.check_button.clicked.connect(self.check)
        self.test_button = QPushButton("Test sync device connection", self)
        self.test_button.setObjectName("testSyncDevice")
        self.test_button.setToolTip("Talk to the SyncLink board without sending any pulse")
        self.test_button.clicked.connect(self.test_device)
        row.addWidget(self.check_button)
        row.addWidget(self.test_button)
        layout.addLayout(row)
        self.status = QLabel("Tick group cameras on the Record tab, choose their lines here, then click "
                             "'Check group setup'.", self)
        self.status.setObjectName("groupCheckStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def check(self) -> bool:
        problems, notes = group_problems(self.controller, self.record_view)
        if problems:
            self.status.setText("Not ready yet:\n• " + "\n• ".join(problems))
            return False
        self.status.setText("Ready: the group can be started from the Record tab." +
                            ("\n" + "\n".join(notes) if notes else "") +
                            "\nPhysical timing and wiring are confirmed only by a hardware validation run.")
        return True

    def test_device(self):
        from camrec.errors import CamrecError
        from camrec.sync.device import find

        url = self.record_view.group_device.text().strip()
        if not url:
            self.status.setText("Choose the SyncLink board first: Record tab → Sync device → 'Set up...'.")
            return
        try:
            device = find(url)
        except CamrecError as exc:
            self.status.setText(f"Sync device setting is not valid: {exc}")
            return
        if device is None:
            self.status.setText("The sync device is not recognised. Click 'Set up...' on the Record tab.")
            return
        if self._task is not None:
            return
        self.test_button.setEnabled(False)
        self.status.setText("Contacting the sync device...")

        def work(_task):
            try:
                return device.hello()
            finally:
                if hasattr(device, "port"):
                    device.stop()

        def done(hello, error):
            self._task = None
            self.test_button.setEnabled(True)
            if error is not None:
                self.status.setText(f"No answer from the sync device: {error}. Check the USB cable and port, "
                                    "close any other program using it, and make sure the board has the SyncLink "
                                    "firmware.")
            else:
                self.status.setText(f"Sync device answered: protocol {hello['protocol_major']}, "
                                    f"board {hello.get('uid', '?')}.")

        self._task = run_task(work, done, name="camrec-sync-hello")
