# Индекс исходников для Codex

`graphify-out/graph.json` содержит навигационный граф исходников: определения, импорты, вызовы и заголовки Markdown. `GRAPH_REPORT.md` показывает основные разделы графа; `manifest.json` позволяет сверить индекс с файлами. Статический анализ не доказывает правильность работы приложения и не заменяет тесты. Например, стили CSS следует читать в `web/style.css`: Graphify отслеживает его содержимое, но не гарантирует отдельные узлы для каждого селектора.

## Изменить и проверить

1. Начните с `PROJECT_STATE.md`. Для поиска используйте `graphify def renderProgress`, `graphify outline sdo_reborn/curriculum.py` или `graphify def syncReferenceSection` из корня проекта. В обычной установочной сборке индекса нет.
2. После правок синхронизируйте документацию и тесты. Если нужна утилита: установите в **отдельное** окружение разработки `python -m pip install graphifyy==0.9.132` (не добавляйте в зависимости приложения). Установка загружает инструмент; построение и проверка ниже работают локально, без ключей API, сетевых запросов и передачи исходников в LLM.
3. Из корня: `graphify update .` и затем `python tools/check_graphify.py`. `update` использует существующий граф/манифест для обновления. Он сохраняет локальные смысловые связи, которых не было в ZIP, если выполняется в том же рабочем дереве. Не заменяйте поверх него личный граф из другой рабочей копии. Если такого индекса не было, Graphify создаёт новый структурный индекс; это не восстанавливает старые ручные заметки. Структурный индекс и заголовки документов не являются семантическим анализом текста. Если проверка на свежесть/целостность не прошла, не объявляйте архив готовым.
4. В ZIP исходников включите как минимум `graphify-out/{graph.json,GRAPH_REPORT.md,manifest.json}` и штатные переносимые метаданные разбиения/меток, если они есть. Не заменяйте их изображением графа или списком модулей. `graphify-out/cache/`, абсолютные пути к интерпретатору, рабочие журналы, персональные заметки из локального графа, ключи и данные студента в передаваемый архив не добавляйте. Для чтения графа Codex нужны JSON и Markdown, HTML-визуализация опциональна. После распаковки архива **проверьте ещё раз**: `python tools/check_graphify.py`.

## База передачи 1.68 и последующих версий

Опубликованный исходный тег 1.67: `OSEK-v1.67`, commit `b5b83d54fd5c26af18c8bed1d77671834ea4013f`. Статус текущей частной версии, релизных проверок и ограничений см. в `PROJECT_STATE.md`. Проект исторически не публикует локальный граф в GitHub; поэтому наличие исходного кода на GitHub ещё не означает, что там лежат прежние локальные аннотации Graphify.

Для изменения группировки прогресса версии 1.69 начните с `graphify def placeProgressEntry`, затем откройте `tools/smoke_progress_groups.py`. Разделитель определяется селектором `#home-progress > .progress-group` в `web/style.css`.

## Навигация в 1.70

Контрольная точка исходников до правок: публичный тег `OSEK-v1.69` (`64014dd507160a895a6b0b4d22d4907e2a78f8f1`). Этот приватный индекс обновлён из графа 1.69, а не построен взамен него. Из корня проекта:

- `graphify def commitOverall` — момент публикации общего процента; `graphify def collectOverall` — формула и охват.
- `graphify def paintUpdateMeter` — разница между измеренным процентом скачивания и индикатором этапа без процента; `graphify def updatePhase` — подписи и единицы.
- `graphify def _target_shape` — ограниченный набор признаков переключателя без адресов и значений. Кнопку копирования, существовавшую в 1.70, убрали в 1.73; не восстанавливайте её при правках парсера.

## Навигация в 1.71

Для формата персонального плана начните с `graphify outline sdo_reborn/plan_periods.py`: `own_ids` подтверждает текущий сеанс, `period_route` разбирает только разрешённый формат ссылки, `visible_intervals` отличает ссылки дат от пунктов семестров. Далее `graphify def _period_confirmation` и `graphify def parse_plan` показывают, где сверяются запрошенный и возвращённый периоды. Через `graphify outline tools/smoke_period_bridge.py` найдите сквозную проверку от HTML через Python Bridge до интерфейса. Этот индекс продолжает приватный граф 1.70; реальные идентификаторы и сеансы не нужны.

Подпись действующего семестра в 1.72: `graphify def paintCourseCatalog` находит место формирования списка опций в `web/app.js`. Парсер 1.71 и смысл поля `selectedSemester` не менялись.

## Навигация в 1.73

- `graphify def presentation` и `graphify outline sdo_reborn/display_plan_cache.py` — перечень разрешённых полей показа, объединение со старым снимком, чтение локального файла. `graphify def load_home_cache` в Bridge проверяет владельца.
- `graphify def eligibleProgressRows`, `graphify def displayedPercent` и `graphify def collectOverall` — общий список для двух главных карточек, округление предметов и среднее программ.
- `graphify def _interval_rows` и `graphify def merge_interval_rows` — чтение явно предложенных интервалов и объединение дисциплин одного семестра. Точки входа сквозных проверок: `tools/smoke_home_cache.py` и `tools/smoke_period_intervals.py`.
- `graphify outline sdo_reborn/session_priority.py` — три уровня доступа к одной сессии и условия, при которых фоновое чтение откладывается. `graphify def backgroundSlot` — ожидание со стороны интерфейса.
- `graphify def _targeted_grant` — проверка одного ранее однозначно определённого периода при открытии курса; `graphify def require_curriculum_course` — выбор между этой проверкой и полным планом. См. `tests/test_focused_course_access.py`, `tests/test_dynamic_semester_count.py` и `tools/smoke_study_priority.py`.

## Навигация в 1.74

- `graphify outline sdo_reborn/progress_batch.py` / `graphify def measure_batch` — сколько измерений выполняется одновременно, когда они откладываются и как обрабатывается пауза сервера. `graphify def readCourseMarks` — передача одной группы из интерфейса. Штатные точки входа проверяют `tools/smoke_progress_batch.py` и `tools/smoke_progress_batch_bridge.py`.
- `graphify def canCheckSavedTarget` и `graphify def openSavedTarget` — какие строки снимка сразу показывают ссылки и что делает нажатие. `graphify def saved_plan_target` / `graphify def saved_target` — проверка в текущем сеансе и получение содержимого за одну операцию. Воспроизведение после перезапуска: `python tools/smoke_cached_targets.py`.
- `graphify def semesterChoices` и `graphify def paintCurriculumSelection` — фильтр по выбранной программе на экране «Предметы и преподаватели»; `tools/smoke_curriculum_semesters.py` проверяет семестры, доступ, смену программы, темы и размеры окна.

## Навигация в 1.75

- `graphify outline sdo_reborn/session_priority.py` — порядок пяти очередей; `graphify def idleDashboardRead` — уступающее другим задачам чтение списков в интерфейсе. `graphify def paintCourseCatalog` — отображение сохранённых строк и семестров.
- `graphify outline sdo_reborn/inbox_sync.py` — нативное расписание для аккаунта. `graphify def _inbox_read` — чтение каждого раздела с общим учётом уже выполненной работы; `graphify def _background` — единственный периодический цикл.
- Регрессии: `tests/test_idle_refresh.py` (конкуренция и смена сеанса), `tools/smoke_idle_dashboard.py` (экран с ранее сохранённым планом).
- `graphify def confirmed_row_key` и `graphify def saved_target` — проверка конкретной строки при частичном ответе; `graphify def openSavedTarget` — одно нажатие в работе без сообщений внутри списка. Сквозные проверки: `tools/smoke_cached_targets.py`, `tools/smoke_cached_catalog.py`.

## Навигация в 1.76

`graphify def openSavedTarget` — переход интерфейса к месту назначения до ожидания данных. `graphify def open_saved_link` и `graphify def open_bookmark` — чтение сохранённой страницы в сеансе владельца; `graphify def saved_link` — разрешённый формат локальной закладки. См. `tools/smoke_immediate_targets.py`: проверка через UI и нативный Bridge с задержанным ответом. Описание формата снимка и проверок из 1.74–1.75 выше относится к тем версиям.
