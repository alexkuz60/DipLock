# База результатов (4.4/4.7): write-API и read-API, TTL строк, PHI-псевдоним

> Появился вместе с срезом 4.4 (01.10.2026): схема — `docs/data-blocks.md` §8.1–§8.4
> (утверждена делегированным решением владельца), порядок внедрения шагов — §8.4.

## Таблицы и их владельцы (кто пишет)

| Таблица | Кто пишет | Что внутри |
|---|---|---|
| `recordings` | `POST /recordings` → `services/recording_store.upsert_recording` | зеркало реестра (B1): паспорт в мини-виде, `digest` (unique — дедуп), `patient_alias`, `created_at`/`accessed_at` (метрика TTL) |
| `sessions`/`epochs`/`dipoles` | legacy `/analyze` (`save_analysis_to_db`) **и** write-API шаг ② (`services/results_store.py`) | `sessions.recording_id`/`kind`/`job_id`/`params_json` — происхождение и параметры прогона UI; `dipoles.method` = `fast_grid`\|`bem_fit` (NULL у legacy) |
| `analyses`/`analysis_bands`/`dipole_points` | write-API шаг ③ — прогон автоотчёта (B7/B6, §8.3) | одна строка на прогон пакета, статус полосы, точки с UNIQUE «эпоха × поддиапазон» |
| `report_runs`/`report_band_summaries`/`report_name_counts`/`report_dynamics` | там же (B13) | история прогонов отчёта; `report_runs.analyses_id` — вариант (а): одна истина на прогон |

**Кто не пишет:** `spectrum`/`evoked` — осознанный предел 4.4 (их агрегаты живут в кэшах
и отчёте); read-API этих таблиц — задача 4.7.

## Инварианты

1. **Один текущий результат на ключ** (правка 18.12.2026, решение владельца):
   БД и файлы задач хранят **последний вариант обработки**, а не историю —
   экономия места на ВМ облака, нейрофизиолог сам решает, пересчитывать ли с
   другими параметрами. Ключ — **вид × запись × объект**: ``sessions`` по
   ``(recording_id, kind)``, объект — стадия ``preprocess``, эпоха
   ``dipole_refine``, канал ``spectrogram``; прогон пакета — последний
   ``analyses`` записи (не занятый отчётом) + ``analyses`` последнего отчёта;
   ``report_runs`` — последний на запись. Новый прогон **заменяет** прежние
   строки вместе с детьми (``epochs``/``dipoles``, ``analysis_bands``/
   ``dipole_points``/``dipole_clusters``, ``report_*``) — пишет
   ``services/results_store.py`` (``_drop_previous_*`` до вставки); файлы задач
   сворачивает ``job_store.retention_key``/``prune_same_key`` (новый успех
   сносит прежний успех и ошибки; сбой прежний успех **не** трогает).
   ``readiness.n_runs`` остаётся в контракте и равен 0/1. **Исключения**:
   ``recordings`` (upsert: одна запись = одна строка, unique по `digest`),
   ``group_analyses``/``hypotheses`` (это не результат обработки одного EDF —
   история прогонов/правил остаётся, см. `docs/rules/group-analysis.md`).
   Накопленное до правки («история, не UPSERT») сворачивает
   `backend/scripts/prune_results.py` (`--apply`, dry-run по умолчанию).
   **Лимит `JOBS_HISTORY_LIMIT`** (обход сирот) вытесняет только файлы задач
   **без ключа хранения** (сравнение пары, чаты ИИ); ключевые — текущие
   результаты записей — живут, пока жива запись: подхват сохранённого результата
   при открытии записи (`docs/rules/dipoles.md`, «Кэш сессии…») читает их
   `result_url`.
2. **TTL строки = TTL записи** (§8.4.3): дочерние строки уходят каскадом вместе с
   записью — `recording_store.drop_recording_rows` вызывает `DELETE /recordings/{id}`,
   строки-сироты (каталога на диске больше нет) подчищает `drop_orphan_rows` —
   **на старте приложения и в `POST /recordings` ПЕРЕД upsert** (строка умершей
   записи с тем же sha256 упёрлась бы в unique-индекс дедупа).
3. **«Записи — не 24 ч»**: `RECORDINGS_TTL_HOURS` по умолчанию `0` (не истекают);
   удаление — `DELETE /recordings/{id}` (каскад: файл + кэши + строки) или вытеснение
   по `RECORDINGS_HISTORY_LIMIT`. Результаты переживают прежний 24-часовый TTL.
4. **PHI-псевдоним** (`services/edf_phi.py`): при регистрации имя пациента и техник из
   заголовка EDF заменяются псевдонимом `Patient-<6 hex>` (B1 «человек (псевдоним)»),
   копия на диске обезличивается, исходные значения не сохраняются **нигде**
   (сайдкар, БД, ответ API). `digest` в сайдкаре/БД — sha256 **исходной загрузки**
   (до анонимизации): дедуп сравнивает повторы исходника, хеш файла на диске другой.
   Сбой обезличивания — отказ регистрации (fail closed, файл удаляется).
   Записи, загруженные до 4.4, автоматически не анонимизируются.
5. **КД — вердикт с базисом** (§2.2 `data-blocks`, concept.md §3): `kd_basis` =
   `{moment_share_x, gof_min, moment_max_nam, moment_basis, gof_basis}` — максимум
   момента **внутри своей полосы** и базисы нормировки обоих порогов
   (`moment_basis` = «доля от максимума поддиапазона», `gof_basis` =
   «абсолютный», константы `KD_MOMENT_BASIS`/`KD_GOF_BASIS` в `core/config.py`);
   пороги задаёт методика (`KD_MOMENT_SHARE`/`KD_GOF_MIN_BY_BAND`/`KD_GOF_MIN`)
   и форма прогона — вердикт `kd_passed` = NULL («не оценено»), пока не заданы
   **оба**, а не 0. **Оба порога методики активны** (29.10.2026): X % момента =
   **5 %** (эксперт), GOF — **по-полосный**: значение формы →
   `KD_GOF_MIN_BY_BAND` → `KD_GOF_MIN` → экспертная интерполяция δ 0.90 → γ 0.775
   (`kd_criteria.default_gof_min`, консультация методики); `kd_basis.gof_min` —
   фактически применённый порог полосы. Паспорт критерия продублирован в
   манифесте прогона (`run_manifest.py`, блок `criteria`, **manifest v3**:
   `kd_gof_min_by_band` — карта фактических порогов) — он рядом с результатом
   каждой задачи.
6. **Внутренние ключи результата задачи**: `run_report` кладёт точки пакета под
   `_package_points`, `summarize_band` — полный счёт имён под `name_counts` в
   агрегатах (§8.4.4 — в БД все имена, не топ-N HTML); `results_store` потребляет
   оба (`pop`) **до** записи файла задачи — в job-файле и ответе UI их нет.

## Read-API сессий (4.7, 02.10.2026)

Чтение строк результатов — вход группового анализа Фазы 5; работает с теми же
таблицами, что write-API (`results_store.list_sessions` / `get_session_detail` /
`list_session_epochs` / `list_session_dipoles`, роуты — `routes.py` №5–8):

* **`GET /sessions`** — страница (`limit`/`offset`, фильтры `recording_id`/`kind`,
  сортировка «новые сверху»); `total` считается **до** пагинации, счётчики детей
  (эпохи / отбраковано / диполи) — тремя групповыми запросами на страницу, не N+1;
* **`GET /sessions/{id}`** — тот же паспорт + `power_bands` (ключи `freq_bands` —
  вход к колонкам мощностей `epochs`);
* **`GET /sessions/{id}/epochs`** — сетка эпох с `powers` (ключ полосы → число
  или **честный `None`** «не измерено»: задачи UI PSD не пишут — нули выдумывать
  нельзя) и `has_artifact` (bool);
* **`GET /sessions/{id}/dipoles`** — строки диполей (MNI-список или `None`,
  фильтр `freq_band`), пагинация по эпохам.

Инварианты read: **404 на неизвестную сессию** (не пустой список — пустой
ответ читался бы как «сессий нет вообще»); чужой `recording_id` в списке —
честная пустая страница; `analyses`/`dipole_points`/`report_*` read-API сессий
не читает — ими владеет групповой анализ (ниже).

## Read-API новой схемы (4.7, окончание, 15.10.2026)

Чтение таблиц write-API 4.4 (`recordings`/`analyses`/`dipole_points`) — роуты
№80–83 (`docs/rules/api-jobs.md`), работа в тех же сервисах, что пишут строки
(`recording_store.list_recordings` / `results_store.list_analyses` /
`get_analysis_detail` / `list_analysis_points`):

* **`GET /recordings`** — страница записей с счётчиками детей (сессии/прогоны/
  отчёты — тремя групповыми запросами, не N+1); «новые сверху», `total` до
  пагинации. **Кандидаты группового анализа** (пара и группа) переехали сюда с
  legacy `GET /sessions` (фронт отбирает записи с детьми + текущую открытую —
  `candidates.ts`); зеркало `recordings` переживает реестр в памяти.
* **`GET /analyses`** — страница прогонов пакета с паспортом записи (join
  `recordings`: `filename`/`patient_alias`) и счётчиками полос/точек; фильтры
  `recording_id`/`kind`;
* **`GET /analyses/{id}`** — паспорт + полосы `analysis_bands` (`state`
  ok/empty, `moment_max_nam` — базис КД); 404 — не найден;
* **`GET /analyses/{id}/points`** — точки `dipole_points` (фильтр `band_key`,
  пагинация «полоса → эпоха»), `kd_basis` + честный `kd_passed=None` «не
  оценено» (§8.4 п.5); 404 — нет прогона.

Инварианты read те же: 404 на неизвестный объект (не пустой список), `total`
до пагинации, `None` — «не измерено», а не 0. Read-API сессий (№5–8) помечен
**DEPRECATED** (OpenAPI `deprecated: true`): его читают только внутренние
связки (`dipoles.csv`, материалы Консилиума) и старые клиенты.

## Готовность записей (раздел «БД») и шаблоны сборки

Визуальный контроль обработанных ЭЭГ-записей (раздел «БД», §3.10
`docs/ui/db.md`) читает **готовность записанных результатов** по стадиям:
`preprocess` (чистка + нарезка эпох), `dipoles` (быстрый расчёт/уточнение),
`package` (пакет поддиапазонов), `report` (автоотчёт), `spectrogram`.
Роуты — №88–89 (`docs/rules/api-jobs.md`), работа — `services/readiness.py`:
`GET /recordings/readiness` (страница, сводка **последнего** прогона каждой
стадии + `n_runs`) и `GET /recordings/{id}/readiness` (карточка с прогонами
стадии). Инварианты те же: один текущий результат на ключ (18.12.2026) —
показываем последний прогон, `n_runs` в контракте остаётся и равен 0/1;
`None` — «не измерено»; legacy-сессии без `recording_id` в готовность не входят.

**Шаблоны сборки/фильтрации** (реиспользуемые запросы; реализация —
`readiness.py`, все — групповые по странице `recording_id`, не N+1):

* **A. Счётчики детей по видам** (сколько прогонов записано):
  ```sql
  SELECT recording_id, kind, COUNT(*) AS n_runs, MAX(created_at) AS last_run_at
  FROM sessions WHERE recording_id IN (:ids) GROUP BY recording_id, kind;
  -- и аналогично analyses / report_runs (без kind)
  ```
* **B. Последний прогон на (запись × стадия) с параметрами**: выборка строк
  `ORDER BY created_at DESC, id DESC` по `:ids` + дедуп по `(recording_id, stage)`
  в коде — оконные функции не нужны (прогонов на запись мало), а
  `params_json` разных задач схлопывается в стабильный словарь
  (`ReadinessStageParamsOut`; у `dipole_refine` параметры скана лежат в
  `params_json.scan`).
* **C. Дети последнего прогона** (одним запросом на вид):
  `SELECT session_id, COUNT(*), SUM(has_artifact) FROM epochs WHERE session_id IN (:ids) GROUP BY session_id;`
  `SELECT analysis_id, COUNT(*) FROM dipole_points WHERE analysis_id IN (:ids) GROUP BY analysis_id;`
  полосы пакета — `analysis_bands WHERE analysis_id IN (:ids)` (у `report_runs`
  полосы берутся через `report_runs.analyses_id`).
* **D. Фильтр «только обработанные»** — `EXISTS` по трём детям:
  ```sql
  WHERE EXISTS (SELECT 1 FROM sessions s WHERE s.recording_id = recordings.recording_id)
     OR EXISTS (SELECT 1 FROM analyses a WHERE a.recording_id = recordings.recording_id)
     OR EXISTS (SELECT 1 FROM report_runs r WHERE r.recording_id = recordings.recording_id)
  ```
* **E. Фильтры паспорта**: `patient_alias = :alias` (точное совпадение
  испытуемого) и `filename ILIKE :search OR patient_alias ILIKE :search`
  (подстрока; в SQLite `ILIKE` → `LOWER LIKE LOWER`).
* **F. Сортировка и пагинация**: `sort=created|name|readiness`. Пагинация — срез
  строк `recordings` **до** сборки стадий (``_page_rows``): стадии страницы
  собирает `_stages_for` только для её id (стоимость ответа — от размера
  страницы, а не от накопленной истории). `created`/`name` — SQL `ORDER BY` +
  `LIMIT/OFFSET`; `readiness` — ключ производный (готовность собирается из
  детей), он считается узкими EXISTS-признаками (``_ready_counts``, без сборки
  стадий), набор id сортируется устойчивой двойной сортировкой (по дате, затем
  по готовности) и режется `offset:limit`. `total` — размер отобранного набора
  до пагинации.

## Групповой анализ: персист прогонов (остаток 4.7, 03.10.2026)

`services/group_analysis.py` — единственный писатель двух таблиц (роуты
№52–55 `docs/rules/api-jobs.md`):

* **`group_analyses`** — снимок **определения**: фильтры (`filters` JSON),
  отпечаток `params_sig` (sha256 фильтров+состава), подпись, размер группы.
  Числа **не замораживаются**: `GET /group/analyses/{id}` пересчитывает
  агрегат по живой БД тем же сервисом, что и `POST /group/aggregate` —
  история хранит «что считалось», а не устаревающие цифры.
* **`group_analysis_members`** — состав в порядке выбора (уникальность
  пары «прогон × запись»); `recording_id` **без FK**: членство убывает
  вместе с записью явным `DELETE` в `recording_store._delete_recording_rows`
  (§8.4.3, тот же приём, что для `sessions`/`analyses`), а сам прогон —
  история и переживает записи (§8.4.2).

Инварианты: история — **не UPSERT** (повтор = новая строка); чтение при
неполной группе — предупреждение «участников в БД N из M сохранённых» в
`warnings` агрегата, а не молчаливая обрезка; 404 на неизвестный прогон;
шлюзы сохранения повторяют шлюзы живого агрегата (неизвестная полоса /
пустая выборка → 400).

## Схема, тесты, связки

- Миграции: `0002_recordings` → `0003_sessions_recording` → `0004_analyses_report`
  → `0005_group_analysis` (определения заморожены; паритет с моделями —
  `tests/test_migrations.py`).
- Тесты: `tests/test_edf_phi.py` (поля заголовка, читаемость после патча),
  `tests/test_recording_store.py` (upsert/каскад/сироты), `tests/test_results_store.py`
  (шаг ②), `tests/test_report_store.py` (шаг ③, КД, полный счёт), `DELETE` — в
  `tests/test_recordings.py`, read-API — `tests/test_results_read.py`
  (страница/паспорт/эпохи/диполи, 404, фильтры, честные `None`) и
  `tests/test_analyses_read.py` (новая схема: записи/прогоны/точки, счётчики,
  deprecated legacy),
  групповой анализ — `tests/test_group_analysis.py` (агрегат, фильтры,
  история/каскад, шлюзы №52–55).
- Лимиты: write-API — best-effort (ошибка не меняет статус задачи, правило 13
  `docs/rules/api-jobs.md`); тесты работают на изолированной tmp-БД
  (`DATABASE_URL` в `tests/conftest.py`).
