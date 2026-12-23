# Локальный агент для общего кабинета

Если нужен только локальный агент Cybercore для входа в `https://app.geocontext.ru` (без локального Геоконтекста и RAG), используется отдельный набор:

```text
python scripts/localagent.py --slug localagent --name "Локальный агент" \
  --agent-image <образ агента с VIEWER-ASSERTION/2> --bundle-image \
  --agent-host localagent.geo-alpha.localhost
```

- `--slug` задаёт короткое имя агента, `--agent-host` — уникальный HTTPS-адрес (по умолчанию `agent-<slug>.geo-alpha.localhost`; адрес `agent.geo-alpha.localhost` занят основным агентом узла).
- `--bundle-image` упаковывает образ агента в архив (`docker save` + gzip); без флага нужен доступ к registry с этим образом. Образ Caddy тянется из публичного Docker Hub или берётся из локального кеша.
- `--service-did` по умолчанию — DID узла `https://geocontext.ru/`; при смене ключа узла передайте актуальный DID.
- Результат — `dist/geocontext-localagent.zip` и `.sha256` (с образом ~133 МБ, без образа — единицы килобайт). Готовый набор хранится в репозитории: `dist/geocontext-localagent.zip` (через Git LFS) и `dist/geocontext-localagent.zip.sha256`.

На компьютере пользователя **Python не нужен**: достаточно Windows 10/11 x64, Docker Desktop с Linux-контейнерами и PowerShell. Нужно распаковать архив и запустить `start.cmd` (он вызывает `start.ps1` в обход политики выполнения; можно запустить и сам `start.ps1`). Скрипт:

1. загружает образ агента (из комплекта или registry) и образ Caddy;
2. поднимает контейнеры `agent` и локальный HTTPS-шлюз Caddy на `127.0.0.1:9443` (если порт занят при первом запуске, автоматически выбирает свободный рядом и сохраняет его в `.local/port`; порт наружу не публикуется);
3. добавляет корневой сертификат локального шлюза в доверенные текущего пользователя Windows;
4. генерирует и сохраняет пароль агента в `.local/agent_password`, определяет DID;
5. регистрирует `app.geocontext.ru` в доверенных сервисах входа агента через `/api/viewer/v2/clients`;
6. печатает адрес, DID и пароль и сохраняет их в `.local/credentials.txt`.

Для подключения к узлу передаются только **адрес агента и DID**, после чего владелец на production-узле выполняет `python manage.py agent add "Имя" <адрес> <DID>` и `python manage.py up` (см. [настройку публичного кабинета](https://github.com/softqwak/geocontext/blob/main/docs/production.md)). Пароль агента остаётся на компьютере пользователя. Повторный запуск `start.cmd` идемпотентен; данные и пароль сохраняются в `.local` и `data`. Вход по такой схеме работает в браузере на том же компьютере (`.localhost` резолвится в `127.0.0.1`); для входа с телефона нужен публичный HTTPS-origin агента.
