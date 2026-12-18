# Правила безопасности и дрейф API

## Правила безопасности

- Не передавать в `head_to_mni` путь-строку вместо `mne.Transform` (использовать `mne.read_trans`).
- CORS: не комбинировать `allow_origins=["*"]` с `allow_credentials=True`.
- Валидировать размер загружаемых EDF-файлов.
- MNE API дрейфует между версиями: `psd_welch`→`compute_psd`, `standard_1020`→`colin27_1020`,
  `read_labels_from_parc`→`read_labels_from_annot`, `baseline` по умолчанию `(None, 0)`,
  `ICA(random_state=…)` → `ICA(rng=…)` (сигнатура 1.13 принимает оба, первый deprecated).
  **`colin27_1020` отдаёт `get_positions()['coord_frame'] == 'mri'`** (surface RAS шаблона),
  а не head, как прежний `standard_1020`: позиции для свинцового поля/сетки/`head_to_mni`
  обязаны быть в head — `spectral._montage_positions` переводит их
  `montage.apply_trans(mne.channels.compute_native_head_t(montage))` (совпадение с
  `raw.set_montage` — до 0,001 мм; разница кадров ≈ (−2, −33, −41) мм и давала «диполи в
  мозжечке», см. `docs/rules/dipoles.md`). Стражи — `tests/test_spectral.py`
  (`test_channel_positions_are_head_frame`) и `tests/test_dipole_scanner.py`.
  Проверяйте актуальный API через тесты.
- Тема автоотчёта («Итоги», `services/report.py`: `THEME_CSS`/`THEME_JS`) — CSS-оверрайды поверх
  разметки `mne.Report` с встроенным **Bootstrap 5.1.1** (селекторы `html[data-theme="dark"]`,
  переменные `--dl-*`, печать — `@media print` с подменой тех же переменных). При обновлении
  MNE/Bootstrap классы секций (`.accordion*`, `.col-2`, `nav.navbar`) могут смениться — после
  апгрейда собрать отчёт и сверить тёмную тему/печать; маркеры защищены `tests/test_report.py`.
- Топокарты (N32) рендерят `mne.viz.plot_topomap` в **Agg**: `matplotlib.use("Agg")` вызывается на
  импорте `services/spectral.py` до первого pyplot (его тянет внутри самого `plot_topomap`), а
  фигура собирается через `Figure` + `FigureCanvasAgg` **без pyplot** — расчёт идёт в потоках
  (`job_manager`, `asyncio.to_thread`), глобальное состояние pyplot там не thread-safe; после
  рендера не должно накапливаться открытых pyplot-фигур (`plt.get_fignums()` — пусто, проверено
  замером 26.09.2026). Дрейф API: `vmin`/`vmax` → `vlim=(…)` (MNE 1.13), `pos` — только (n, 2),
  3 колонки XYZ отклоняются; контракт зафиксирован `tests/test_spectral.py`.
- specparam (1/f + пики спектра, шаг 2.4) дрейфует так же: пакет переименован из FOOOF,
  стабильного 2.0 нет (в venv — `2.0.0rc7`), API результата — `results.get_params('aperiodic'|'peak')`,
  а не атрибуты `*_params_` из FOOOF 1.x. В коде используется минимум API (`SpectralModel.fit` +
  `get_params`), кривая фона считается по параметрам сама — всё зафиксировано
  `tests/test_spectral.py`; отказ фита глотается в `warnings`, а не роняет задачу.
- ICA: `method='fastica'` требует `scikit-learn` — без него `ica.fit` падает `ImportError`
  (N8: ошибка глоталась в warning, ветка была мертва всегда). `find_bads_eog`/`compute_proj_eog`
  без EOG-каналов кидают `RuntimeError: No EOG channel(s) found` — прокси-фолбэк
  `find_bads_eog(ch_name=['Fp1','Fp2'])` с `measure='correlation', threshold=0.5`
  (дефолтный z-score 3.0 при малом числе компонент не срабатывает даже на corr −0.999,
  замер 24.09.2026). ICA фитится на high-pass-копии 1 Гц, `ica.apply` — на исходном raw.
- Фильтровать band-specific фильтром continuous **raw** до нарезки, а не короткие эпохи. Дизайн
  фильтра (метод FIR/IIR, переходные полосы) — только через `services/filter_design.py`; формула
  переходных полос MNE `"auto"` зафиксирована числом и защищена дрейф-тестом
  (`docs/rules/filters.md`).
- `n_jobs='cuda'` (локальный ресурс, `services/gpu.py`): MNE 1.13 допускает его **только**
  для `method='fir'` (filter/notch) и `method='fft'` (реземплинг) — в IIR-ветку/`spectrum_fit`
  строка ушла бы в joblib и упала, поэтому `band_filter_kwargs` не добавляет `n_jobs` при
  `method='iir'`, а `filter_n_jobs()` возвращает `'cuda'` лишь при включённом тумблере **и**
  рабочем CuPy (без второго условия MNE залогировал бы «CUDA not used»). CuPy —
  опциональная зависимость (`backend/requirements-gpu.txt`, в `requirements.txt` его нет:
  CI без GPU); детекция без расчёта — `GET /api/v1/resource`, контракт и гейты —
  `tests/test_gpu.py`. Проба в `gpu.py` **функциональная** (FFT + компиляция ядра nvrtc):
  `init_cuda` проверяет только устройство, а без заголовков тулкита (`cupy-cuda12x[ctk]`)
  фильтр падает `RuntimeError: Failed to find CUDA headers` на первом ядре (живой случай
  02.10.2026) — сломанная среда обязана давать `usable=false` с причиной, а не падающую
  задачу. Дрейф: единственный бэкенд MNE для CUDA — CuPy, `n_jobs` у
  notch/resample обязан оставаться `int | str | None`.
- Единицы EDF: часть файлов без physical dimension MNE читает как «вольты» (в 1e6 раз больше) —
  есть авто-детект масштаба (`_ensure_physical_units`) и переменная `EDF_UNITS`.
- Brodmann-атлас — `PALS_B12_Brodmann` (метки `Brodmann.N`), а не `aparc.a2009s`; нужен `nibabel`.
- BEM fsaverage и transform разрешает `services/fsaverage_assets.py` (задача «FreeSurfer»,
  02.10.2026): сначала **готовые файлы установки** (`fsaverage/bem/fsaverage-5120-5120-5120-bem-sol.fif`,
  `fsaverage-trans.fif`), затем дисковый кэш `cache_dir/bem/`, затем **расчёт чистым MNE** из
  исходников (`.surf` → `make_bem_model` + `make_bem_solution`, ico-4 ≈62 с один раз;
  `fsaverage-fiducials.fif` → `get_ras_to_neuromag_trans`, в файл — head→mri, как у установки;
  замер 02.10.2026: поверхности совпали бит-в-бит, трансформ — 3.2e-07). Источник виден в
  `/init-status` (`sources`) и `/meta` (`bem_source`/`trans_source`); `*_source` отвечают без
  расчёта. Average reference должна быть применена (`projection=False`), иначе `mne.fit_dipole` падает.
- `mne.fit_dipole` требует `Evoked` (не массив) и дорог — используйте `dipole_fit_decim`.
- `mne.fit_dipole` возвращает `Dipole.gof` **в процентах** (`dipole.py`: `gof * 100`),
  а `pos` — это **фиксированная** позиция, а не стартовая точка оптимизации. Контракт проекта
  — доля 0..1: нормализация `/ 100.0` на границе сервиса (`dipole_fitter`, `dipole_scanner`),
  инвариант — фейки в тестах отдают проценты, как настоящий MNE.
- События EDF+ (шаг 2.7, MNE 1.13): TAL-разделитель длительности — `\x15`, а не `\x14`
  (иначе «длительность» читается отдельным описанием); `mne.find_events(raw, stim_channel='auto')`
  падает ('auto' — не имя канала: нужен вызов без параметра или конкретное имя);
  `raw.drop_channels` не принимает `verbose`; `events_from_annotations` без совпадений кидает
  свой `ValueError` — проверка описания и свои тексты ошибок собираются до вызова
  (`docs/rules/events.md`).
- Сигналы вьюера (2.5) отдаются **бинарным контейнером** `DPS1` (magic + uint32 LE + JSON-заголовок +
  float32 LE, канало-мажорно), а не JSON: 64k точек × 18 каналов в JSON не влезают. Чтение EDF —
  `preload=False` блоками; единицы контейнера всегда мкВ (опора на `units_autoscaled`, не на повторный
  авто-детект), min/max считаются по корзинам одним `get_data`-блоком с
  `np.minimum/maximum.reduceat`, уровни вне `signal_levels` → 400. Формат меняется только синхронно в
  `backend/app/services/recording_signals.py`, `backend/app/schemas/analysis.py`
  (`RecordingSignalsHeader`) и `frontend/src/shared/lib/signalFrame.ts`.
- **Записи просмотра не дублируются** (дедуп загрузок): `POST /recordings` считает sha256 содержимого
  в том же проходе по чанкам (`app/api/uploads.py`: `save_upload(..., with_digest=True)`), реестр ищет запись по отпечатку и
  при совпадении **возвращает существующую** с `deduplicated=true` (200), а только что записанный каталог
  удаляет — копий на диске не появляется. Отпечаток + паспорт лежат в сайдкаре `recording.json` каталога
  записи (`write_sidecar`/`read_sidecar`), поэтому дедуп переживает рестарт: при первом обращении реестр
  лениво поднимает записи с диска (`_ensure_index`, `owned=False` — такие каталоги `clear()`/`_drop` НЕ
  удаляют, их сносит `prune_orphans` по TTL). Легаси-каталоги без сайдкара реестр не видит — их и дубли
  чистит разовый скрипт `backend/scripts/dedupe_recordings.py` (dry-run по умолчанию, `--apply` удаляет,
  попутно пишет сайдкары). Не заменяйте sha256 на «имя+размер»: копия с другим именем не поймается, а
  разные записи одного размера склеятся; корневые файлы каталога загрузок (`data/edf/test.edf`) не
  трогаются никогда — обход только по каталогам. Тесты: `backend/tests/test_recordings.py`
  (дедуп, сайдкар, восстановление, prune), `backend/tests/test_recording_cleanup.py`.
- Слои визуализации (огибающая треков) считаются min/max по корзине, а не «каждый N-й отсчёт»: иначе
  прореживание срезает пики артефактов — то, ради чего раздел существует. Пирамида сигналов строится
  лениво при первом запросе уровня и кэшируется на диске; уровни задаются `SIGNAL_LEVELS`, бюджет точек
  на ×1 — `SIGNAL_BASE_POINTS`.
- Слои результата вьюера (срез 2.6) — DOM поверх canvas-треков, а не часть uPlot: зоны артефактов,
  границы эпох, штриховка отброшенных. Контракт типов и цветов живёт в `frontend/src/shared/lib/artifacts.ts`
  (реэкспорт из `shared/state/edfParams.ts`), геометрия/фикстура — в `shared/lib/viewerLayers.ts`,
  отрисовка — в `app/sections/viewer/TrackLayers.tsx`. Цвета — токены темы (`--color-artifact-*`),
  заливка через `color-mix`, hex в JS не дублируется. У загруженной записи до запуска стадии слоёв
  нет (`layers: null`) — UI не имитирует обработку; после стадии приходит результат задачи
  (`source: 'result'`, срез 2.7), причём слоты стадий не перетирают друг друга. Детерминированная
  фикстура `demoLayers` (`source: 'demo'`) осталась только демо-кадру (`DEMO_SOURCE_ID`) и вьюеру
  без пропа слоёв — для отладки (см. `docs/rules/edf-viewer.md`).
  Слои и курсор делят одну систему координат с canvas-треками через `timeToX`/`xToTime`
  в `shared/lib/viewerMath.ts`.
- Предподготовка записи (2.7): стадия = задача (`kind=preprocess`) через общий `job_manager`, файл
  записи не удаляется. Контракт `PreprocessResult` (`backend/app/schemas/analysis.py`) отдаётся
  `app/services/preprocess.py`; `filter`/`artifacts`/`epochs` считаются на **свежем** сигнале (параметры
  фильтра уходят в запрос любой стадии), снимок параметров фиксируется в момент запуска кнопки
  (`stageSignature` + `markStageApplied(stage, signature)`), ошибка стадии показывается текстом.
  Детектор артефактов возвращает `zones` с каналами — аннотации MNE их не хранят. Пирамида сигналов
  остаётся «сырой» **намеренно и подписано** (шаг 2.5, N14): пилюля вьюера «треки: исходный сигнал без
  фильтра» с числовым паспортом (метод FIR/IIR, ядро, краевой буфер) и АЧХ-отклик в панели;
  перевод её на отфильтрованный сигнал — отдельный срез, а не тихая подмена данных
  (`docs/rules/filters.md`).
- Экспорт окна (2.8) — **клиентский, без запросов**: данные уже в браузере, сервер не пересчитывает
  экран. Чистые модули `shared/lib/exportWindow.ts` (CSV, имя файла, деления шкалы, раскладка и сборка
  снапшота) и `shared/lib/download.ts` (Blob → ссылка → скачивание); кнопки — `viewer/ExportActions.tsx`
  в полосе вьюера, т.к. им нужны окно/каналы/canvas'ы треков (регистрируются в `TrackStack` через
  `canvasesRef`/`registerCanvas` — ref, а не состояние). CSV — длинный формат
  `time_sec,channel,min_uv,max_uv` (строка на пару «корзина × канал»): кадр уровня ×k прорежен
  сервером, выдавать его за полноразрешённый сигнал нельзя. PNG склеивается из canvas'ов uPlot плюс
  свои подписи/шкала/зоны/эпохи; canvas не читает CSS-токены — цвета через `getComputedStyle` с
  hex-fallback; отсутствие `toBlob` → текст ошибки, а не пустой файл.
- Ассет среза МРТ (3.2) — **только статический PNG с бэкенда**, UI пиксели не считает: `<image href>`
  в SVG, координаты — из общей геометрии проекций. Границы тома (`MRI_BOUNDS`-Python ↔
  `MNI_BRAIN_BOUNDS`-TS) и знаки плоскостей обязаны совпадать — обе стороны сверяет
  `tests/test_mri_slices.py::test_geometry_matches_frontend`; разошлись — срез уедет относительно
  сетки. Том (`T1`/`brainmask`) читается через `nibabel`, приводится к MNI-сетке 1 мм (без
  `head_to_mni` для пути-строки) и кэшируется на диске с версией; срез отдаётся с ETag/304 и
  заголовком фактического миллиметра, поэтому запросы кэшируемы и не попадают в `/analyze`.

> Перенесено дословно из прежнего `AGENTS.md` (разделы: «Правила безопасности»).
> Правьте правила здесь; `AGENTS.md` держит только ссылку на этот файл.
> Правило ведения документации — `docs/rules/docs.md`.
>
> Часть пунктов про форматы данных и кэши продублирована в `docs/data_map.md`
> (там — с путями, лимитами и ключами инвалидации).
