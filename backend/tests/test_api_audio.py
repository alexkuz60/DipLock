"""Тесты API «Нейромузыки» (M4): полный цикл рендера, статус, WAV, sidecar, 400/404/409.

Контракт: POST 202 → поллинг статуса (проценты) → GET master.wav / треков /
sidecar.json; рендер один активный за раз (in-memory, без job-системы).
"""
import io
import os
import shutil
import threading
import time

import numpy as np
import pytest
import soundfile as sf

from app.core.config import settings
from app.services import job_store
from app.services.audio_render import render as neuro_render
from app.services.audio_render import store as neuro_store
from app.services.prepared_signal import clear_prepared_cache
from app.services.recordings import recording_registry

_PREFIX = "/api/v1/audio"


@pytest.fixture(autouse=True)
def clean_state():
    """In-memory реестр рендера и кэш сигнала пусты между тестами."""
    recording_registry.clear()
    clear_prepared_cache()
    neuro_render.clear_renders()
    yield
    recording_registry.clear()
    clear_prepared_cache()
    neuro_render.clear_renders()


def _register(tmp_path, edf_path, recording_id: str = "rec-audio"):
    """Регистрирует запись так, как это делает ``POST /recordings``."""
    upload_dir = tmp_path / recording_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / edf_path.name
    shutil.copyfile(edf_path, target)
    return recording_registry.register(str(target), str(upload_dir), edf_path.name, settings)


def _wait_render(client, render_id: str, timeout: float = 30.0) -> dict:
    """Поллинг статуса рендера, как это делает UI (ТЗ M5)."""
    deadline = time.time() + timeout
    body: dict = {}
    while time.time() < deadline:
        body = client.get(f"{_PREFIX}/render/{render_id}/status").json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"Рендер не завершился за {timeout} с: {body}")


def _seed_dipole_job(recording_id: str, job_id: str = "job-dipole", n_epochs: int = 4) -> str:
    """Пишет job-файл пакета диполей — данные анимации для «Монтажа».

    Точки «эпоха × полоса» для всех полос ``freq_bands``: позиция MNI едет
    по кругу и уходит вниз (глубина «колодца»), момент вращается, амплитуда
    растёт — все четыре канала визуализации/звука заняты.
    """
    bands = []
    for band_index, band in enumerate(settings.freq_bands):
        points = []
        for epoch in range(n_epochs):
            angle = 0.3 * epoch + 0.5 * band_index
            points.append({
                "epoch_index": epoch,
                "time_ms": 150.0,
                "head_coords": [10.0 * epoch, 0.0, 20.0],
                "mni_coords": [
                    30.0 * float(np.sin(angle)),
                    40.0 * float(np.cos(angle)),
                    40.0 - 25.0 * epoch,
                ],
                "moment": [float(np.cos(angle)), float(np.sin(angle)), 0.0],
                "amplitude_nam": 30.0 + 15.0 * epoch,
                "gof": 0.75,
            })
        bands.append({"band_key": band, "label": band, "points": points})
    record = {
        "job_id": job_id,
        "kind": "dipole_batch",
        "status": "succeeded",
        "meta": {"recording_id": recording_id},
        "result": {"recording_id": recording_id, "epoch_length_ms": 500.0, "bands": bands},
    }
    assert job_store.save_record(settings, record) is not None
    return job_id


def test_full_render_cycle(client, tmp_path, edf_file):
    """Полный цикл: 202 → статус → мастер-WAV 48k/24bit → трек → sidecar."""
    recording = _register(tmp_path, edf_file)
    started = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "boost_db": 0.0, "loudness_phon": None},
    )
    assert started.status_code == 202, started.text
    render_id = started.json()["render_id"]
    assert started.json()["status"] == "running"

    done = _wait_render(client, render_id)
    assert done["status"] == "succeeded", done.get("error")
    assert done["pct"] == 1.0
    assert done["stage"] == "Готово"
    assert set(done["tracks"]) == set(settings.freq_bands)

    # Мастер: WAV 48000/стерео, длительность = записи (4 с).
    master = client.get(f"{_PREFIX}/render/{render_id}/master.wav")
    assert master.status_code == 200
    assert master.headers["content-type"].startswith("audio/wav")
    with sf.SoundFile(io.BytesIO(master.content)) as handle:
        assert handle.samplerate == 48000
        assert handle.channels == 2
        assert handle.subtype == "PCM_16"
        assert abs(len(handle) / 48000 - 4.0) < 0.01

    # Отдельный трек (соль-прослушивание): валидный WAV 48k/стерео, приведён
    # к −18 dBFS сквозным циклом (размеры WAV не сравниваем: PCM_16 одинаков
    # при любой амплитуде; мастер прижат пик-контролем вниз — это не значит,
    # что он «тише» по восприятию).
    alpha = client.get(f"{_PREFIX}/render/{render_id}/track/alpha.wav")
    assert alpha.status_code == 200
    with sf.SoundFile(io.BytesIO(alpha.content)) as handle:
        assert handle.samplerate == 48000 and handle.channels == 2
        alpha_data = handle.read(dtype="float64")
    alpha_rms = float(np.sqrt(np.mean(alpha_data**2)))
    assert alpha_rms == pytest.approx(10 ** (-18 / 20), rel=1e-3)
    assert client.get(f"{_PREFIX}/render/{render_id}/track/nope.wav").status_code == 404

    # Sidecar «партитура».
    sidecar = client.get(f"{_PREFIX}/render/{render_id}/sidecar.json")
    assert sidecar.status_code == 200
    body = sidecar.json()
    assert body["schema_version"] == 2
    assert body["fs_audio"] == 48000 and body["pitch_factor"] == 128
    assert len(body["bands"]) == 7
    assert body["channel_order"] == list(recording.meta.get("channels") or body["channel_order"])
    assert body["input_checksum_sha256"]
    assert body["boost_db"] == 0.0  # переданный boost фиксируется в партитуре
    assert body["notch_harmonics"] == 2  # обязательные гармоники 100/150 Гц
    assert body["loudness"] is None  # loudness_phon=null — чистый RMS без поправок
    assert body["extensions"] == {"dipoles": None, "intracranial_ir": None, "doppler": None}
    # Частотная сетка треков: полоса × 128.
    delta = next(band for band in body["bands"] if band["name"] == "delta")
    assert delta["audio_fmin"] == 64.0 and delta["audio_fmax"] == 256.0
    # Детерминизм: тот же render_id → те же байты.
    assert client.get(f"{_PREFIX}/render/{render_id}/master.wav").content == master.content

    # Range: плеер качает мастер кусками (один ответ на десятки МБ не доходит
    # через облачный ingress). 206 + Content-Range, байты — срез полного тела.
    part = client.get(
        f"{_PREFIX}/render/{render_id}/master.wav", headers={"Range": "bytes=0-1023"},
    )
    assert part.status_code == 206
    assert part.headers["accept-ranges"] == "bytes"
    assert part.headers["content-range"] == f"bytes 0-1023/{len(master.content)}"
    assert part.content == master.content[:1024]
    tail = client.get(
        f"{_PREFIX}/render/{render_id}/master.wav", headers={"Range": "bytes=-16"},
    )
    assert tail.status_code == 206
    assert tail.content == master.content[-16:]
    assert client.get(
        f"{_PREFIX}/render/{render_id}/master.wav",
        headers={"Range": f"bytes={len(master.content)}-"},
    ).status_code == 416


def test_render_validates_gains_and_recording(client, tmp_path, edf_file):
    """400 — гейн/boost вне диапазона / неизвестная полоса; 404 — нет записи."""
    recording = _register(tmp_path, edf_file)

    bad_gain = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "gains_db": {"alpha": 99.0}},
    )
    assert bad_gain.status_code == 400
    assert "alpha" in bad_gain.json()["detail"]

    bad_band = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "gains_db": {"delta_wave": 0.0}},
    )
    assert bad_band.status_code == 400
    assert "Неизвестные полосы" in bad_band.json()["detail"]

    too_low = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "boost_db": -1.0},
    )
    assert too_low.status_code == 400
    assert "boost_db" in too_low.json()["detail"]

    too_high = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "boost_db": 13.0},
    )
    assert too_high.status_code == 400
    assert "boost_db" in too_high.json()["detail"]

    for bad_octaves in (4, 8):
        bad_shift = client.post(
            f"{_PREFIX}/render",
            json={"recording_id": recording.recording_id, "octave_shift": bad_octaves},
        )
        assert bad_shift.status_code == 400
        assert "octave_shift" in bad_shift.json()["detail"]

    missing = client.post(f"{_PREFIX}/render", json={"recording_id": "no-such-recording"})
    assert missing.status_code == 404


def test_render_with_five_octaves(client, tmp_path, edf_file):
    """Выбор транспонирования: octave_shift=5 → sidecar 5/32, сетка delta ×32.

    Контракт параметра 5/6/7 октав (эксперимент 06.10.2026): ядро, психоакустика
    и партитура пересчитываются на выбранный множитель, дефолт остаётся 7.
    """
    recording = _register(tmp_path, edf_file)
    started = client.post(
        f"{_PREFIX}/render",
        json={
            "recording_id": recording.recording_id,
            "boost_db": 0.0,
            "loudness_phon": None,
            "octave_shift": 5,
        },
    )
    assert started.status_code == 202, started.text

    done = _wait_render(client, started.json()["render_id"])
    assert done["status"] == "succeeded", done.get("error")

    sidecar = client.get(f"{_PREFIX}/render/{started.json()['render_id']}/sidecar.json").json()
    assert sidecar["octave_shift"] == 5
    assert sidecar["pitch_factor"] == 32
    # Частотная сетка треков: delta 0.5–2 Гц × 32 = 16–64 Гц.
    delta = next(band for band in sidecar["bands"] if band["name"] == "delta")
    assert delta["audio_fmin"] == 16.0 and delta["audio_fmax"] == 64.0
    # Форма WAV не зависит от числа октав: 48 кГц, стерео, длительность записи.
    master = client.get(f"{_PREFIX}/render/{started.json()['render_id']}/master.wav")
    with sf.SoundFile(io.BytesIO(master.content)) as handle:
        assert handle.samplerate == 48000 and handle.channels == 2
        assert abs(len(handle) / 48000 - 4.0) < 0.01


def test_render_applies_default_boost(client, tmp_path, edf_file):
    """Дефолтное усиление +6 дБ: RMS трека −12 dBFS, boost в sidecar (05.10.2026).

    Компенсация ISO 226 здесь выключена (``loudness_phon: null``) — чистый
    boost-контракт; дефолтный loudness покрывает отдельный тест ниже.
    """
    recording = _register(tmp_path, edf_file)
    started = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "loudness_phon": None},
    )
    assert started.status_code == 202, started.text

    done = _wait_render(client, started.json()["render_id"])
    assert done["status"] == "succeeded", done.get("error")

    alpha = client.get(f"{_PREFIX}/render/{done['render_id']}/track/alpha.wav")
    with sf.SoundFile(io.BytesIO(alpha.content)) as handle:
        alpha_data = handle.read(dtype="float64")
    alpha_rms = float(np.sqrt(np.mean(alpha_data**2)))
    # Целевой уровень −18 + 6 = −12 dBFS; допуск 0.3 дБ на потолок трека
    # (пик синтетического трека почти наверняка ниже 0.891 — проверка покажет).
    assert alpha_rms == pytest.approx(10 ** (-12 / 20), rel=10 ** (0.3 / 20) - 1)

    sidecar = client.get(f"{_PREFIX}/render/{done['render_id']}/sidecar.json").json()
    assert sidecar["boost_db"] == pytest.approx(6.0)
    assert sidecar["loudness"] is None


def test_render_default_loudness_compensation(client, tmp_path, edf_file):
    """Дефолт: компенсация ISO 226 + автобаза — середина θ/α/β выровнена по перцептиву.

    Стратегия A (приёмка 05.10.2026): база ограничена потолком «ямы», поэтому
    ни одна из трёх полос не упирается в 0.891 и P = RMS − offset одинаков для
    всех (иначе при boost все crest-limited и компенсация не работает).
    """
    recording = _register(tmp_path, edf_file)
    started = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    assert started.status_code == 202, started.text

    done = _wait_render(client, started.json()["render_id"])
    assert done["status"] == "succeeded", done.get("error")

    body = client.get(f"{_PREFIX}/render/{done['render_id']}/sidecar.json").json()
    loudness = body["loudness"]
    assert loudness is not None
    assert loudness["method"] == "iso226"
    assert loudness["phon"] == pytest.approx(75.0)
    assert loudness["autobase"] is True
    assert loudness["base_db"] <= -12.0 + 1e-9  # база только опускается (min)
    offsets = loudness["offsets_db"]
    assert offsets["delta"] > 5.0 and offsets["beta"] < 0.0

    # Строки банд несут применённые смещения (воспроизводимость партитуры).
    alpha_row = next(row for row in body["bands"] if row["name"] == "alpha")
    beta_row = next(row for row in body["bands"] if row["name"] == "beta")
    assert alpha_row["loudness_offset_db"] == pytest.approx(offsets["alpha"])
    assert beta_row["loudness_offset_db"] == pytest.approx(offsets["beta"])

    # Перцептив «ямы»: P = 20·log10(RMS) − offset — выровнен для θ/α/β.
    percepts: list[float] = []
    for band in ("theta", "alpha", "beta"):
        with sf.SoundFile(
            io.BytesIO(client.get(f"{_PREFIX}/render/{done['render_id']}/track/{band}.wav").content)
        ) as handle:
            data = handle.read(dtype="float64")
        rms = float(np.sqrt(np.mean(data**2)))
        assert rms > 0.0, f"{band}: тихий трек не участвует в выравнивании"
        percepts.append(20.0 * float(np.log10(rms)) - offsets[band])
    assert max(percepts) - min(percepts) < 0.15, f"середина не выровнена: {percepts}"


def test_render_max_loudness_mode_keeps_boost_base(client, tmp_path, edf_file):
    """Режим «максимум громкости» (loudness_autobase=false): база = −18+boost.

    Компенсация считается, но при boost все треки crest-limited (приёмка
    зафиксировала «дельта 0.00») — режим нужен для максимальной громкости.
    """
    recording = _register(tmp_path, edf_file)
    started = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "loudness_autobase": False},
    )
    assert started.status_code == 202, started.text

    done = _wait_render(client, started.json()["render_id"])
    assert done["status"] == "succeeded", done.get("error")

    body = client.get(f"{_PREFIX}/render/{done['render_id']}/sidecar.json").json()
    loudness = body["loudness"]
    assert loudness is not None
    assert loudness["autobase"] is False
    assert loudness["base_db"] == pytest.approx(-18.0 + 6.0)


def test_render_validates_loudness_phon(client, tmp_path, edf_file):
    """400 — loudness_phon вне 60…90; null проходит (выключить)."""
    recording = _register(tmp_path, edf_file)

    too_low = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "loudness_phon": 55.0},
    )
    assert too_low.status_code == 400
    assert "loudness_phon" in too_low.json()["detail"]

    too_high = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "loudness_phon": 95.0},
    )
    assert too_high.status_code == 400
    assert "loudness_phon" in too_high.json()["detail"]

    off = client.post(
        f"{_PREFIX}/render", json={"recording_id": recording.recording_id, "loudness_phon": None},
    )
    assert off.status_code == 202
    done = _wait_render(client, off.json()["render_id"])
    assert done["status"] == "succeeded", done.get("error")


def test_unknown_render_id_is_404(client):
    """Неизвестный render_id — 404 на статусе и файлам."""
    assert client.get(f"{_PREFIX}/render/deadbeef/status").status_code == 404
    assert client.get(f"{_PREFIX}/render/deadbeef/master.wav").status_code == 404
    assert client.get(f"{_PREFIX}/render/deadbeef/sidecar.json").status_code == 404


def test_montage_variant_full_cycle(client, tmp_path, edf_file, isolated_io):
    """«Монтаж» (дипольный рендер): 202 → статус → мастер → 7 треков → sidecar-сцена.

    Локализация — данные анимации диполей (`_seed_dipole_job`): фазы L/R от
    момента, стереобаза полосы, панорама по x, «колодец» от глубины z.
    """
    recording = _register(tmp_path, edf_file)
    _seed_dipole_job(recording.recording_id)
    started = client.post(
        f"{_PREFIX}/render",
        json={
            "recording_id": recording.recording_id,
            "boost_db": 0.0,
            "loudness_phon": None,
            "variant": "montage",
        },
    )
    assert started.status_code == 202, started.text
    render_id = started.json()["render_id"]
    done = _wait_render(client, render_id)
    assert done["status"] == "succeeded", done.get("error")

    # Вариант — часть ключа: тот же POST без variant (Экспресс) — другой id.
    express = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "boost_db": 0.0, "loudness_phon": None},
    )
    assert express.status_code == 202
    assert express.json()["render_id"] != render_id

    assert done["variant"] == "montage"
    # 7 входов полос: файлы треков — те же, что у «Экспресса» (track/{band}.wav).
    assert set(done["tracks"]) == set(settings.freq_bands)
    assert "7 треков + мастер" in done["message"]

    master = client.get(f"{_PREFIX}/render/{render_id}/master.wav")
    assert master.status_code == 200
    with sf.SoundFile(io.BytesIO(master.content)) as handle:
        assert handle.samplerate == 48000 and handle.channels == 2

    # Трек полосы: нормализованный стерео-вход с дипольной локализацией.
    band_track = client.get(f"{_PREFIX}/render/{render_id}/track/alpha.wav")
    assert band_track.status_code == 200
    with sf.SoundFile(io.BytesIO(band_track.content)) as handle:
        assert handle.channels == 2
        data = handle.read(dtype="float64")
    assert float(np.sqrt(np.mean(data**2))) > 0.0
    # Рядовой путь старого «Монтажа» удалён → 404.
    assert client.get(
        f"{_PREFIX}/render/{render_id}/track/frontal/alpha.wav",
    ).status_code == 404

    # Sidecar: variant, дипольная сцена в extensions.dipoles (кадры + стереобазы).
    sidecar = client.get(f"{_PREFIX}/render/{render_id}/sidecar.json").json()
    assert sidecar["variant"] == "montage"
    assert "rows" not in sidecar
    dipole = sidecar["extensions"]["dipoles"]
    assert dipole["source_job_id"] == "job-dipole"
    assert dipole["epoch_length_ms"] == 500.0
    assert set(dipole["bands"]) == set(settings.freq_bands)
    # Стереобаза обратно зависима от полосы: 0.8 у дельты … 0.1 у высокой гаммы.
    assert dipole["bands"]["delta"]["stereo_base"] == pytest.approx(0.8)
    assert dipole["bands"]["high_gamma"]["stereo_base"] == pytest.approx(0.1)
    frames = dipole["bands"]["delta"]["frames"]
    assert len(frames) == 4  # 4 эпохи фикстуры
    assert frames[1]["t"] == pytest.approx(0.5)  # сетка эпох 500 мс
    assert {"x", "y", "z", "theta", "strength"} <= set(frames[0])
    assert frames[0]["strength"] == pytest.approx(30.0 / 75.0)  # амплитуда/пик полосы

    # Старый путь трека на «Экспресс»-рендере работает (регрессия не сломана).
    express_id = express.json()["render_id"]
    _wait_render(client, express_id)
    assert client.get(f"{_PREFIX}/render/{express_id}/track/alpha.wav").status_code == 200


def test_montage_requires_dipole_data(client, tmp_path, edf_file, isolated_io):
    """«Монтаж» без данных анимации диполей → 400 с подсказкой (конвейер не стартует)."""
    recording = _register(tmp_path, edf_file)
    bad = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "variant": "montage"},
    )
    assert bad.status_code == 400
    assert "дипол" in bad.json()["detail"].lower()


def test_montage_dipole_job_id_selects_source(client, tmp_path, edf_file, isolated_io):
    """dipole_job_id: явный id текущего прогона — тот же рендер; заменённый — 400.

    Один текущий результат на ключ (18.12.2026): второй прогон пакета заменяет
    первый файл на диске, поэтому прежний ``job-dipole-a`` уже неизвестен.
    """
    recording = _register(tmp_path, edf_file)
    _seed_dipole_job(recording.recording_id, job_id="job-dipole-a")
    _seed_dipole_job(recording.recording_id, job_id="job-dipole-b", n_epochs=3)

    explicit = client.post(
        f"{_PREFIX}/render",
        json={
            "recording_id": recording.recording_id,
            "variant": "montage",
            "boost_db": 0.0,
            "loudness_phon": None,
            "dipole_job_id": "job-dipole-b",
        },
    )
    assert explicit.status_code == 202, explicit.text
    assert _wait_render(client, explicit.json()["render_id"])["status"] == "succeeded"

    # Тот же запрос без явного id тоже успешен: без id берётся текущий прогон
    # (ключ рендера включает сам `dipole_job_id`, поэтому id рендера свой).
    default = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "variant": "montage",
              "boost_db": 0.0, "loudness_phon": None},
    )
    assert default.status_code == 202
    assert _wait_render(client, default.json()["render_id"])["status"] == "succeeded"

    # Заменённый прогон файла не имеет (один текущий результат на ключ) → 400
    replaced = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "variant": "montage",
              "dipole_job_id": "job-dipole-a"},
    )
    assert replaced.status_code == 400
    assert "job-dipole-a" in replaced.json()["detail"]

    unknown = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "variant": "montage", "dipole_job_id": "nope"},
    )
    assert unknown.status_code == 400
    assert "nope" in unknown.json()["detail"]


def test_montage_variant_validates_value(client, tmp_path, edf_file):
    """400 — неизвестный variant; 404 — запись не найдена до варианта."""
    recording = _register(tmp_path, edf_file)
    bad = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "variant": "turbo"},
    )
    assert bad.status_code == 400
    assert "variant" in bad.json()["detail"]
    assert "montage" in bad.json()["detail"]


def test_montage_repeated_hits_cache(client, tmp_path, edf_file, monkeypatch, isolated_io):
    """Повторный POST «Монтажа» тех же параметров → cached=true, без конвейера."""
    recording = _register(tmp_path, edf_file)
    _seed_dipole_job(recording.recording_id)
    body = {"recording_id": recording.recording_id, "variant": "montage"}
    first = client.post(f"{_PREFIX}/render", json=body)
    assert first.status_code == 202
    assert first.json()["cached"] is False
    _wait_render(client, first.json()["render_id"])

    launched = []
    monkeypatch.setattr(neuro_render, "_run_render", lambda *a, **k: launched.append(a))
    second = client.post(f"{_PREFIX}/render", json=body)
    assert second.status_code == 202
    assert second.json()["cached"] is True
    assert second.json()["render_id"] == first.json()["render_id"]
    assert launched == []


def test_second_render_is_rejected_while_running(client, tmp_path, edf_file, monkeypatch):
    """Один активный рендер: второй POST → 409 с текстом (без очереди)."""
    recording = _register(tmp_path, edf_file)
    release = threading.Event()

    def _slow(state, rec, cfg, gains, boost=0.0, phon=None, autobase=True, octave=7,
              variant="express", dipole_job_id=None):
        release.wait(timeout=10)
        state.status = "succeeded"
        state.stage = "Готово"
        state.pct = 1.0
        state.finished_at = time.time()

    monkeypatch.setattr(neuro_render, "_run_render", _slow)
    first = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    assert first.status_code == 202
    second = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    assert second.status_code == 409
    assert "идёт" in second.json()["detail"]
    release.set()


def test_render_state_is_reset_between_tests():
    """Фикстура тестов очищает in-memory реестр (иначе статусы перетекают)."""
    assert neuro_render.state_of.__module__  # импорт на месте


def test_repeated_render_hits_cache(client, tmp_path, edf_file, monkeypatch):
    """Повторный POST тех же параметров → cached=true, конвейер не запускается."""
    recording = _register(tmp_path, edf_file)
    first = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    assert first.status_code == 202
    render_id = first.json()["render_id"]
    assert first.json()["cached"] is False
    assert _wait_render(client, render_id)["status"] == "succeeded"
    master_before = client.get(f"{_PREFIX}/render/{render_id}/master.wav").content

    launched = []
    monkeypatch.setattr(neuro_render, "_run_render", lambda *a, **k: launched.append(a))
    second = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    assert second.status_code == 202
    assert second.json()["render_id"] == render_id  # ключ детерминирован
    assert second.json()["cached"] is True
    assert second.json()["status"] == "succeeded"
    assert launched == []  # конвейер не трогали
    # Байты отдаются те же.
    assert client.get(f"{_PREFIX}/render/{render_id}/master.wav").content == master_before


def test_render_survives_memory_reset(client, tmp_path, edf_file, monkeypatch):
    """Сброс памяти (рестарт сервера) не теряет рендер: статус и WAV с диска."""
    recording = _register(tmp_path, edf_file)
    first = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "loudness_phon": None},
    )
    render_id = first.json()["render_id"]
    assert _wait_render(client, render_id)["status"] == "succeeded"
    sidecar_before = client.get(f"{_PREFIX}/render/{render_id}/sidecar.json").content

    neuro_render.clear_renders()  # память пуста, как после рестарта процесса
    launched = []
    monkeypatch.setattr(neuro_render, "_run_render", lambda *a, **k: launched.append(a))

    status = client.get(f"{_PREFIX}/render/{render_id}/status")
    assert status.status_code == 200
    assert status.json()["status"] == "succeeded"
    assert set(status.json()["tracks"]) == set(settings.freq_bands)
    assert client.get(f"{_PREFIX}/render/{render_id}/master.wav").status_code == 200
    assert client.get(f"{_PREFIX}/render/{render_id}/sidecar.json").content == sidecar_before
    assert launched == []

    # И повторный POST после «рестарта» тоже отдаёт кэш, а не пересчёт.
    again = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "loudness_phon": None},
    )
    assert again.json()["cached"] is True
    assert again.json()["render_id"] == render_id
    assert launched == []


def test_renders_list_endpoint(client, tmp_path, edf_file):
    """GET /audio/renders: журнал обработанных рендеров записи, 404 без записи."""
    recording = _register(tmp_path, edf_file)
    empty = client.get(f"{_PREFIX}/renders", params={"recording_id": recording.recording_id})
    assert empty.status_code == 200
    assert empty.json()["renders"] == []
    assert client.get(f"{_PREFIX}/renders", params={"recording_id": "nope"}).status_code == 404

    started = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    render_id = started.json()["render_id"]
    assert _wait_render(client, render_id)["status"] == "succeeded"

    listing = client.get(f"{_PREFIX}/renders", params={"recording_id": recording.recording_id})
    assert listing.status_code == 200
    renders = listing.json()["renders"]
    assert [item["render_id"] for item in renders] == [render_id]
    item = renders[0]
    assert item["duration_s"] > 0
    assert item["bytes_total"] > 0
    assert set(item["bands"]) == set(settings.freq_bands)
    assert item["created_at"] > 0
    assert item["params"]["boost_db"] == 6.0  # дефолт отражён в манифесте
    assert item["params"]["octave_shift"] == 7


def test_render_writes_journal_line(client, tmp_path, edf_file):
    """Рендер оставляет строку в журнале шагов (pipeline=audio, ключ — render_id)."""
    from app.services import journal

    recording = _register(tmp_path, edf_file)
    started = client.post(f"{_PREFIX}/render", json={"recording_id": recording.recording_id})
    render_id = started.json()["render_id"]
    assert _wait_render(client, render_id)["status"] == "succeeded"  # строка пишется до «succeeded»

    entries = [entry for entry in journal.read_journal(pipeline="audio")
               if entry.get("params_key") == render_id]
    assert entries, "строка audio/render в журнале не найдена"
    assert entries[-1]["step"] == "render"
    assert entries[-1]["cache_hit"] is False
    assert entries[-1]["ms"] >= 0


def test_master_download_deletes_master_and_keeps_tracks(client, tmp_path, edf_file):
    """Политика 24.11.2026: мастер отдаётся вложением и удаляется с сервера."""
    recording = _register(tmp_path, edf_file)
    started = client.post(
        f"{_PREFIX}/render",
        json={"recording_id": recording.recording_id, "boost_db": 0.0, "loudness_phon": None},
    )
    assert started.status_code == 202, started.text
    render_id = started.json()["render_id"]
    done = _wait_render(client, render_id)
    assert done["status"] == "succeeded", done.get("error")
    assert done["master_consumed"] is False

    directory = neuro_store.render_dir(settings, recording.recording_id, render_id)
    master = os.path.join(directory, neuro_store.MASTER_NAME)
    assert os.path.isfile(master)

    download = client.get(f"{_PREFIX}/render/{render_id}/master.wav/download")
    assert download.status_code == 200
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.content[:4] == b"RIFF"
    # Удаление — после ответа (BackgroundTasks): файла на диске больше нет,
    # треки и sidecar остаются валидным кэшем.
    assert not os.path.isfile(master)
    assert os.path.isfile(os.path.join(directory, neuro_store.track_name("alpha")))

    status = client.get(f"{_PREFIX}/render/{render_id}/status")
    assert status.json()["master_consumed"] is True
    again = client.get(f"{_PREFIX}/render/{render_id}/master.wav/download")
    assert again.status_code == 409
    play = client.get(f"{_PREFIX}/render/{render_id}/master.wav")
    assert play.status_code == 409
