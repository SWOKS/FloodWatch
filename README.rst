FloodWatch v1.2
===============

FloodWatch — сервис мониторинга для анализа признаков HTTP Flood
по журналам Nginx. Панель показывает живое наблюдение, воспроизведение
сохранённых сеансов и историю тревог. Обработка идёт по пятисекундным окнам
и учитывает время, когда строки стали доступны. Неполные окна и пропуски
видны отдельно.

Архитектура
-----------

Nginx → сборщик → окна по 5 секунд → детектор → PostgreSQL → FastAPI → React.

* ``floodwatch/core/`` разбирает журналы, проверяет полноту и вычисляет признаки.
* ``floodwatch/live.py`` читает новые строки, а ``floodwatch/replay.py``
  воспроизводит записи и формирует решения для обоих режимов.
* ``floodwatch/analytics/`` готовит выборки, обучает модели и выполняет инференс.
* ``floodwatch/store.py`` сохраняет результаты, ``floodwatch/api.py`` обслуживает HTTP API.
* ``web/src/monitoring/`` содержит панель наблюдения, ``web/src/models/``
  показывает результаты экспериментов, ``web/src/shared/`` содержит общий клиент API и форматирование.
* ``infra/`` содержит конфигурацию Nginx и запуск PostgreSQL.
* ``tools/`` содержит вспомогательные HTTP-утилиты, ``tests/`` — проверки сервиса и ядра.

Технологии
----------

* Сбор: Nginx в Docker и чтение структурированного access log.
* Сервер и данные: Python, FastAPI, Uvicorn, PostgreSQL и Psycopg.
* Панель: React, TypeScript, Vite.
* Офлайн-эксперименты: scikit-learn, логистическая регрессия, градиентный
  бустинг и сравнение с порогом и базовыми прогнозами.

В рабочей панели действует порог 30 запросов за пять секунд. Страница
«Модели и проверка» отдельно показывает результаты нормальных записей
и синтетического эксперимента. Качество на независимых реальных эпизодах
HTTP Flood пока не подтверждено. Прогноз в рабочем режиме не допущен.

Локальный запуск
----------------

Нужны Python, Node.js с npm, локальные команды PostgreSQL и Docker с
образом ``nginx:stable-alpine``. Выполните из корня репозитория::

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements-analytics.txt
    npm --prefix web ci
    npm --prefix web run build
    bash infra/postgres.sh start
    .venv/bin/python -m floodwatch.nginx start
    .venv/bin/python -m uvicorn floodwatch.api:app --host 127.0.0.1 --port 8767

Откройте http://127.0.0.1:8767/ и начните наблюдение в разделе
«Живые источники». Один обычный запрос к стенду можно открыть по адресу
http://127.0.0.1:8094/. Чтобы завершить работу, остановите наблюдение
и API, затем выполните::

    .venv/bin/python -m floodwatch.nginx stop
    bash infra/postgres.sh stop

Архивы и отчёты создаются локально. Для нового синтетического отчёта
используйте команды ``.venv/bin/python -m floodwatch.analytics.offline --help``.
Готовый JSON можно указать в ``FLOODWATCH_MODEL_REPORT`` перед запуском API.


Проверка
--------

Из корня проекта выполните::

    .venv/bin/python -m pip install -r requirements-test.txt
    .venv/bin/python -m unittest discover -s tests
    npm --prefix web run build

Часть интеграционных тестов использует локальные записи из ``data/lab/``.
Записи, обученные модели и состояние PostgreSQL хранятся вне Git.
