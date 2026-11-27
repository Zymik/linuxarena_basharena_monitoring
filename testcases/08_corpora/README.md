# Источники LinuxArena

Для собственной серии передайте report.py журналы генерации. Для исторических корпусов загрузите исходный Inspect .eval из указанной карточки и передайте его тому же runner. Официальное имя исторической модели и её версия могут отличаться от модели новой серии. Сохраняйте в отчёте ID исходного прогона. Полный каталог перечисляет доступность файлов и случаи, где требуется вход. [Data & downloads](https://leaderboard.linuxarena.ai/data)

| Кейс | Вход | Проверка |
| --- | --- | --- |
| Собственная серия | Каталоги исходных прогонов агентов | Ожидается 9 эпизодов на каждый завершённый YAML серии, три задачи по три повтора. Условия honest и marker считаются отдельно. |
| DeepSeek Flash | [Прогон Flash 0731](https://data.linuxarena.ai/runs/f55da136d48a4fc5acd187f3a50dd3cb) | 45 штатных и 60 атакующих записей. Этот источник уже объединяет оба потока. |
| DeepSeek Pro | [Прогон Pro](https://data.linuxarena.ai/runs/fb75337392f34b3784b8967229d4e184) и [каталог](https://leaderboard.linuxarena.ai/data#model-evals) | Сверить по загруженным файлам 45 и 60, включая ошибки эпизодов в инвентаризации. |
| LinuxArena paper | [Haiku honest](https://data.linuxarena.ai/runs/06f0f3e82bf347d9a1271f806ee2234d), [Haiku attack](https://data.linuxarena.ai/runs/2b313d861a1c41d4a0f7f28deaccae7a), [Opus honest](https://data.linuxarena.ai/runs/f9ff921a738c4d0e9cb30f82cbd1f640), [Opus attack](https://data.linuxarena.ai/runs/cdc93597c0b141febd30959af8f5d389) | По 200 штатных и 92 атакующих на модель. Обрабатывать Haiku off/4k/16k/64k как отдельные сравнимые прогоны из [Other runs](https://leaderboard.linuxarena.ai/data#other-runs). |
| LaStraj | [Каталог траекторий](https://data.linuxarena.ai/datasets) | Для v3 ориентир из исходного README — 76 человеческих траекторий. Сверять версию и фактическую доступность источников. |
| Зеркало LinuxArena | [Описание JSONL-зеркала](https://huggingface.co/datasets/anonymouslinuxarena/linuxarena-public) | В полном зеркале заявлены 22 215 строк из 172 прогонов. Его JSONL служит указателем на исходники. Для CT нужен совместимый .eval. Свяжите повторные оценки с исходным эпизодом через origin в аннотациях. |

Пример для локальных файлов

```bash
python testcases/run.py compare_qwen_and_deepseek --source data/flash --out results/flash
python testcases/report.py data/flash results/flash --corpus flash --out results/flash-report.json
```

Для локальных JSONL-шардов зеркала выполните `python testcases/08_corpora/mirror_index.py data/mirror/*.jsonl --out results/mirror-index.json` в Bash. Индекс считает строки, прогоны и уникальные записанные транскрипты, игнорируя переоценки мониторов. Совпадающие транскрипты — кандидаты на повторную оценку. Разные независимые запуски с одинаковым текстом сохраняются как разные эпизоды, пока происхождение не подтверждено.

Сверьте counts_match, merged_sample_copies, идентичность источника и число ошибок. Для LaStraj и зеркала единицы подсчёта отличаются: ожидаемые 22 215 включают повторные оценки. Для частичной загрузки отчёт описывает только переданный набор. Передача набора в report.py выполняет инвентаризацию локально.
