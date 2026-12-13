"""DAQ reader layout checks using small native-format samples."""

import json

import numpy as np

from camrec.align.importers.openephys import read_digital as read_oe
from camrec.align.importers.spikeglx import read_digital as read_sglx


def test_open_ephys_binary_ttl_events(tmp_path):
    folder = tmp_path / "events" / "node" / "TTL"
    folder.mkdir(parents=True)
    (tmp_path / "structure.oebin").write_text(json.dumps({
        "events": [{"folder_name": "node/TTL", "sample_rate": 30000}],
    }), encoding="utf-8")
    np.save(folder / "states.npy", np.array([1, -1, 2, -2], dtype=np.int16))
    np.save(folder / "sample_numbers.npy", np.array([30, 60, 90, 120], dtype=np.int64))
    signal = read_oe(tmp_path / "structure.oebin")
    assert signal.sample_rate_hz == 30000
    assert signal.channels == ("TTL1", "TTL2")
    assert signal.edges("TTL1") == [(0.001, 1), (0.002, 0)]


def test_spikeglx_nidq_word_bits(tmp_path):
    meta = tmp_path / "run.nidq.meta"
    meta.write_text("niSampRate=1000\nnSavedChans=2\nsnsMnMaXaDw=1,0,0,1\n", encoding="utf-8")
    np.array([[0, 0], [0, 1], [0, 3], [0, 2]], dtype="<i2").tofile(tmp_path / "run.nidq.bin")
    signal = read_sglx(meta)
    assert signal.sample_rate_hz == 1000
    assert signal.edges("XD0") == [(0.001, 1), (0.003, 0)]
    assert signal.edges("XD1") == [(0.002, 1)]
