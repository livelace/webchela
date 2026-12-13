# Tasks

## 1. Зависимости и каркас пакета

- [ ] 1.1 Добавить `mcp` (с пином минорной версии) в requirements.txt и проверить установку: `pip install -r requirements.txt` проходит, `python -c "import mcp"` успешен
- [ ] 1.2 Создать пакет `webchela/mcp/` (`__init__.py`, `__main__.py`, `client.py`, `server.py`, `config.py`) и проверить: `python -m webchela.mcp --help` выводит справку без обращения к демону

## 2. Конфигурация и gRPC-клиент со сборкой чанков

- [ ] 2.1 Реализовать `config.py`: чтение env/CLI-флагов (`WEBCHELA_GRPC_TARGET`, `WEBCHELA_MCP_TRANSPORT`, `WEBCHELA_MCP_HTTP_HOST/PORT/TOKEN`, `WEBCHELA_MCP_MAX_CONCURRENT`, `WEBCHELA_MCP_QUEUE_TIMEOUT`, `WEBCHELA_MCP_TASK_TIMEOUT`, `WEBCHELA_MCP_MAX_BODY_CHARS`) с дефолтами из design.md; проверить юнит-тестом, что env перекрывает дефолты
- [ ] 2.2 Реализовать в `client.py` gRPC-клиент: `get_load()` и `run_task(task) -> list[Result]` со сборкой чанков (накопление до `end=true`, `Result.FromString`), таймаутом `WEBCHELA_MCP_TASK_TIMEOUT` и ошибкой при обрыве стрима без `end=true`; проверить юнит-тестом на локальном тестовом gRPC-сервере: многочанковый `Result` собирается без потерь, обрыв стрима даёт ошибку
- [ ] 2.3 Добавить семафор параллелизма (`WEBCHELA_MCP_MAX_CONCURRENT`) и таймаут очереди вокруг `run_task`; проверить юнит-тестом, что (лимит+1)-я одновременная задача ждёт слота, а при истечении `WEBCHELA_MCP_QUEUE_TIMEOUT` получает ошибку очереди

## 3. MCP-сервер и инструменты

- [ ] 3.1 Реализовать `server.py` на FastMCP: инструмент `get_daemon_load` (проброс `GetLoad`); проверить юнит-тестом, что инструмент возвращает cpu/mem/score из ответа тестового gRPC-сервера
- [ ] 3.2 Реализовать инструмент `visit_pages(urls, cookies, browser_type, geometry, proxy, instance_tab, scripts, return_body, return_screenshots, max_body_chars)`: сборка `Task`, вызов `run_task`, формирование ответа (текстовый summary по URL со status/title/content_type, body с обрезкой по `max_body_chars` и признаком обрезки, скриншоты как image content); проверить юнит-тестом на тестовом gRPC-сервере: параметры задачи собираются 1-в-1, изоляция (два параллельных вызова с разными cookies/proxy дают разные `Task`), 404 не является ошибкой RPC, отсутствие скриншотов — сообщение, а не ошибка
- [ ] 3.3 Реализовать транспорты: stdio по умолчанию, streamable-http с token-аутентификацией и fail-fast при http без токена; логирование в stderr (имя инструмента, начало/конец, длительность); проверить: `python -m webchela.mcp` поднимает stdio-сессию (инициализация протокола отвечает), запуск http без `WEBCHELA_MCP_HTTP_TOKEN` завершается ошибкой конфигурации, запрос без токена получает 401

## 4. Документация

- [ ] 4.1 Дописать раздел в README.md: назначение MCP-сервера, запуск (stdio/http), переменные окружения, пример конфигурации клиента (Claude Desktop / MCP-клиент) — проверить, что указанные команды соответствуют реализованному CLI
- [ ] 4.2 Добавить пример вызова инструментов в README (visit_pages с cookies и скриншотом, get_daemon_load) и проверить формат примеров against фактическим схемам инструментов

## 5. Интеграционная проверка

- [x] 5.1 Поднять живой демон (docker или локально) и выполнить end-to-end: `get_daemon_load` возвращает реальные метрики; `visit_pages(["https://example.com"], return_body=true)` возвращает title/status/body; `visit_pages` со `return_screenshots=true` возвращает валидный PNG image content — зафиксировать результаты в README (раздел «Проверка»)
