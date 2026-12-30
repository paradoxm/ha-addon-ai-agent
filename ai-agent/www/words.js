"use strict";

// The console in other languages: for each, what to say instead of the English phrase. One more
// language is one more list, and the tests see that no phrase is missing from it.
window.agentWords = {
    ru: {
        // The page, in the order it is written. Some phrases go around a link or a piece of code.
        "agent": "агент",
        "Agent": "Агент",
        "Choose the agent": "Выбрать агента",
        "Menu": "Меню",
        "version": "версия",
        "account": "аккаунт",
        "skills": "навыки",
        "queue": "очередь",
        "updates": "обновления",
        "New chat": "Новый чат",
        "Start a fresh conversation": "Начать новый разговор",
        "Search past conversations": "Поиск по прошлым разговорам",
        "Past conversations": "Прошлые разговоры",
        "Skills, permissions and updates": "Навыки, разрешения и обновления",
        "Settings": "Настройки",
        "Terminal": "Терминал",
        "terminal": "терминал",
        "Dismiss this message": "Скрыть это сообщение",
        "Dismiss": "Скрыть",
        "Conversation": "Разговор",
        "Click to rename": "Нажмите, чтобы переименовать",
        "New conversation": "Новый разговор",
        "model": "модель",
        "effort": "глубина",
        "mode": "режим",
        "Nothing yet. A skill is picked up automatically when it fits, or name it outright.":
            "Пока пусто. Подходящий навык включится сам, или назовите его прямо.",
        "newest": "к последним",
        "Warnings and failed tool calls from this conversation":
            "Предупреждения и ошибки инструментов в этом разговоре",
        "Summarises the conversation so far. It cannot shrink the fixed overhead — system prompt, tool definitions, skill metadata — so on a short conversation the figure barely moves.":
            "Заменяет разговор его кратким пересказом. Постоянную часть — системные инструкции, описания инструментов и навыков — сжать нельзя, поэтому в коротком разговоре цифра почти не изменится.",
        "compact": "сжать",
        "Message the agent — Enter sends, Shift+Enter for a new line":
            "Сообщение агенту. Shift+Enter — новая строка",
        "Sign in first, in the terminal that opens":
            "Сначала войдите: терминал откроется сам",
        "You can write to the agent after it is downloaded":
            "Писать агенту можно будет, когда он скачается",
        "Send": "Отправить",
        "Close": "Закрыть",
        "Filter by title or first message": "Поиск по названию или первому сообщению",
        "No conversations match.": "Таких разговоров нет.",
        "Notices": "Уведомления",
        "What the CLI reported alongside this conversation — a refused request, an unknown command, a tool call that failed. Kept out of the messages on purpose.":
            "Что программа агента сообщила по ходу разговора: отклонённый запрос, неизвестная команда, ошибка инструмента. В самом разговоре этого намеренно нет.",
        "Usage": "Лимиты",
        "Skills": "Навыки",
        "Permissions": "Разрешения",
        "MCP": "MCP",
        "Memory": "Память",
        "Config": "Конфигурация",
        "Updates": "Обновления",
        "refresh": "обновить",
        "Nothing installed yet.": "Пока ничего не установлено.",
        "Add or replace": "Добавить или заменить",
        "Drop a": "Перетащите сюда",
        "here, or click to choose": "или нажмите, чтобы выбрать",
        "The name comes from": "Название берётся из поля",
        "in the archive's": "в файле",
        ". Uploading one that is already installed replaces it. Each agent gets a copy of its own, and deleting a skill here deletes it from all of them.":
            " внутри архива. Если такой навык уже есть, он будет заменён. Каждый агент получает свою копию, а удаление здесь удаляет навык у всех.",
        "Install skill": "Установить навык",
        "The agent's settings as JSON": "Настройки агента в формате JSON",
        "format": "выровнять",
        "reload": "перечитать",
        "Save": "Сохранить",
        "No MCP servers are configured.": "Серверы MCP не настроены.",
        "Servers are added in the": "Чтобы добавить сервер, откройте",
        "with": "и выполните",
        ", which is where a command, its environment and any tokens belong. A server switched off here keeps its definition — secrets included — so switching it back on restores it exactly as it was.":
            ": там же задаются команда сервера, её окружение и токены. Описание выключенного здесь сервера сохраняется вместе с секретами, поэтому после включения он будет точно таким, как был.",
        "Servers that come from an installed plugin are not listed: those belong to the plugin, and it is the plugin that turns them on and off.":
            "Серверов из установленных плагинов здесь нет: ими управляет сам плагин.",
        "Instructions for every conversation": "Указания для каждого разговора",
        "The agent reads this before every conversation in this add-on — house rules, how you want things phrased, what to leave alone. Markdown, no schema. A":
            "Агент читает это перед каждым разговором в этом дополнении: правила дома, как вам отвечать, чего не трогать. Обычный текст или Markdown. Файл",
        "in a project folder adds to it rather than replacing it.":
            "в папке проекта дополняет это, а не заменяет.",
        "The agent's configuration": "Конфигурация агента",
        "The agent's own file. It writes this itself, so saving is refused while it is working, and what you type replaces the file whole.":
            "Собственный файл агента. Агент пишет его сам, поэтому сохранить его можно, только когда агент не работает; ваш текст заменит файл целиком.",
        "It can hold credentials.": "Здесь могут быть пароли и ключи.",
        "Editing it wrongly can break the sign-in, which the terminal can put back.":
            "Ошибка в файле может сбить вход в аккаунт; войти снова можно в терминале.",
        "Five hours": "Пять часов",
        "This week": "Эта неделя",
        "{days} days": "Лимит на {days} дн.",
        "Work stops at {week}% of the {days}-day allowance.":
            "Работа остановится на {week}% лимита на {days} дн.",
        "Work is held: the {days}-day allowance is {percent}% used and this add-on stops at {threshold}%.":
            "Работа приостановлена: лимит на {days} дн. израсходован на {percent}%, а дополнение останавливается на {threshold}%.",
        "installed": "установлена",
        "available": "доступна",
        "channel": "канал",
        "automatic": "автоматически",
        "check now": "проверить",
        "Update": "Обновить",
        "An update is written to the add-on's own volume, so it outlives a restart, and keeps going if you close this page. Updating is refused while this agent is working, so its program is never swapped out from under a run. The other agents are not held up.":
            "Обновление хранится в данных дополнения, поэтому переживает перезапуск, и продолжается, если закрыть страницу. Пока агент работает, обновить его нельзя, чтобы не подменить программу на ходу. Остальным агентам это не мешает.",

        // What the script says.
        "empty": "пустой",
        "unexpected {type} response": "неожиданный ответ: {type}",
        "malformed response: {error}": "ответ не удалось разобрать: {error}",
        "b": "Б",
        "kb": "КБ",
        "mb": "МБ",
        "Could not switch the agent: {error}": "Не удалось переключить агента: {error}",
        "Plugins needing attention: {names}.": "Проблемы с плагинами: {names}.",
        "Marketplaces and plugins refreshed.": "Каталоги и плагины обновлены.",
        "no detail given": "подробностей нет",
        "Installing {target}. Started {when} — this keeps running if you close the page.":
            "Устанавливается {target}. Начато {when}; страницу можно закрыть, установка продолжится.",
        "Downloading: a minute or two, and it can be used. This keeps running if you close the page.":
            "Скачивается: минута-две, и им можно пользоваться. Страницу можно закрыть, скачивание продолжится.",
        "after the download": "после скачивания",
        "Last attempt failed: {error}": "Последняя попытка не удалась: {error}",
        "Last attempt interrupted: {error}": "Последняя попытка прервана: {error}",
        "Updated {previous} → {installed} at {when}.": "Обновлено {previous} → {installed}, {when}.",
        "Installed {installed} at {when}.": "Установлена версия {installed}, {when}.",
        "Checked at {when} — {installed} was already the newest on this channel.":
            "Проверено {when}: {installed} — новейшая версия на этом канале.",
        "Nothing has been installed from here yet.": "Отсюда ещё ничего не устанавливали.",
        "{agent_name} {available_version} is available. Settings → Updates installs it.":
            "Доступна версия {agent_name} {available_version}. Установить: Настройки → Обновления.",
        "not installed": "не установлен",
        "not checked": "не проверялось",
        "on": "вкл.",
        "off": "выкл.",
        "Installing…": "Устанавливается…",
        "Update → {available_version}": "Обновить → {available_version}",
        "Reinstall {update_channel}": "Переустановить {update_channel}",
        "Install": "Установить",
        "Downloads it into the add-on's own volume": "Скачивает в данные дополнения",
        "Work is held: the weekly allowance is {percent}% used and this add-on stops at {threshold}%.":
            "Работа приостановлена: недельный лимит израсходован на {percent}%, а дополнение останавливается на {threshold}%.",
        "Work is held: the five-hour allowance is {percent}% used and this add-on stops at {threshold}%.":
            "Работа приостановлена: пятичасовой лимит израсходован на {percent}%, а дополнение останавливается на {threshold}%.",
        "It resets {when}.": "Он восстановится {when}.",
        "A new turn is refused, and one already going is frozen where it stands.":
            "Новые запросы отклоняются, а начатая работа заморожена.",
        "signed in": "вход выполнен",
        "auto · {update_channel}": "авто · {update_channel}",
        "manual": "вручную",
        "Last checked {when}": "Последняя проверка: {when}",
        "Not checked yet this run": "После запуска ещё не проверялось",
        "Cannot reach the add-on API: {error}": "Нет связи с API дополнения: {error}",
        "you": "вы",
        "context {left}% free — {used} of {limit} tokens used":
            "контекст свободен на {left}% — занято {used} из {limit} токенов",
        "{left}% free": "свободно {left}%",
        "1 new notice": "1 новое уведомление",
        "{count} new notices": "новых уведомлений: {count}",
        "tool error": "ошибка инструмента",
        "api error": "ошибка API",
        "notice": "уведомление",
        "The run failed.": "Не удалось выполнить.",
        "The agent had not read what you said last; send it again.":
            "Последнее сообщение агент не прочитал, отправьте его ещё раз.",
        "Untitled": "Без названия",
        "{title} — click to rename": "{title} — нажмите, чтобы переименовать",
        "Conversation name": "Название разговора",
        "Could not rename: {error}": "Не удалось переименовать: {error}",
        "paused": "пауза",
        "working": "работает",
        "cancel": "остановить",
        "Stops this turn — the same as pressing Esc in the terminal":
            "Останавливает работу, как Esc в терминале",
        "let it go": "продолжить",
        "Carries on from where it stopped, whatever the allowance says":
            "Продолжает с того же места, несмотря на лимит",
        "Could not let it go: {error}": "Не удалось продолжить: {error}",
        "cancelling…": "останавливается…",
        "Could not cancel: {error}": "Не удалось остановить: {error}",
        "Compacting…": "Разговор сжимается…",
        "{command} failed: {error}": "Не удалось выполнить {command}: {error}",
        "{count} waiting — not seen by the agent yet": "Ждут, агент их ещё не видел: {count}",
        "remove": "убрать",
        "Could not remove: {error}": "Не удалось убрать: {error}",
        "Lost track of the conversation: {error}": "Потеряна связь с разговором: {error}",
        "Could not send: {error}": "Не удалось отправить: {error}",
        "Could not compact: {error}": "Не удалось сжать: {error}",
        "Could not start a new conversation: {error}": "Не удалось начать новый разговор: {error}",
        "{messages} messages": "сообщений: {messages}",
        "Could not resume: {error}": "Не удалось вернуться к разговору: {error}",
        "Rename this conversation": "Переименовать разговор",
        "Delete this conversation": "Удалить разговор",
        "delete?": "удалить?",
        "Press again to delete — there is no undo": "Нажмите ещё раз, чтобы удалить; вернуть будет нельзя",
        "Could not delete: {error}": "Не удалось удалить: {error}",
        "New title": "Новое название",
        "save": "сохранить",
        "saving…": "сохраняется…",
        "Could not list conversations: {error}": "Не удалось получить список разговоров: {error}",
        "{files} files": "файлов: {files}",
        "no SKILL.md": "нет SKILL.md",
        "No description in this skill's frontmatter.": "У этого навыка нет описания.",
        "download": "скачать",
        "replace": "заменить",
        "Choose a .tar.gz — it replaces whatever its SKILL.md names":
            "Выберите .tar.gz — он заменит навык, названный в его SKILL.md",
        "delete": "удалить",
        "confirm": "точно?",
        "Could not delete {name}: {error}": "Не удалось удалить {name}: {error}",
        "Could not list skills: {error}": "Не удалось получить список навыков: {error}",
        "{name} is not a .tar.gz. A skill is uploaded as a gzipped tar.":
            "{name} — не .tar.gz. Навык загружается архивом .tar.gz.",
        "{name} is {size}; the limit is 256 mb.": "{name} занимает {size}, а можно не больше 256 МБ.",
        "Upload failed: {error}": "Не удалось загрузить: {error}",
        "Your changes are not saved yet.": "Изменения ещё не сохранены.",
        "{path} — not written yet": "{path} — файла пока нет",
        "{count} characters": "Символов: {count}",
        "the top level must be a JSON object": "на верхнем уровне должен быть объект JSON",
        "Valid JSON.": "JSON без ошибок.",
        "Saving…": "Сохраняется…",
        "Saved.": "Сохранено.",
        "Everywhere": "Везде",
        "available in every conversation": "доступны в каждом разговоре",
        "This folder only": "Только эта папка",
        "configured for the folder the conversation runs in": "настроены для папки, в которой идёт разговор",
        "{name} is on": "{name} включён",
        "{name} is off": "{name} выключен",
        "no command recorded": "команда не указана",
        "Could not read the MCP servers: {error}": "Не удалось прочитать серверы MCP: {error}",
        "Could not switch {name} on: {error}": "Не удалось включить {name}: {error}",
        "Could not switch {name} off: {error}": "Не удалось выключить {name}: {error}",
        "Could not start the update: {error}": "Не удалось начать обновление: {error}",
        "checking…": "проверяется…",
        "Could not check for updates: {error}": "Не удалось проверить обновления: {error}",
        "any moment now": "с минуты на минуту",
        "in {minutes} min": "через {minutes} мин",
        "in {hours} hr {rest} min": "через {hours} ч {rest} мин",
        "in {hours} hr": "через {hours} ч",
        "in 1 day": "через 1 день",
        "in {days} days": "через {days} дн.",
        "not reported": "нет данных",
        "{percent}% used": "израсходовано {percent}%",
        "Work stops at {threshold}%": "Работа остановится на {threshold}%",
        "Resets {when}": "Восстановится {when}",
        "reset time not reported": "когда восстановится, неизвестно",
        "Work is held until this resets": "До восстановления работа приостановлена",
        "The add-on will try again {when}.": "Дополнение попробует снова {when}.",
        "Signing in again in the terminal usually fixes it.": "Обычно помогает снова войти через терминал.",
        "no reason given": "причина не указана",
        "The plan's allowance could not be read: {reason}.": "Не удалось узнать лимит тарифа: {reason}.",
        "Work is never held back on a reading that cannot be had.": "Работу это не останавливает.",
        "Over the figure this add-on stops at: a new turn is refused, and a running one is frozen where it stands until the window resets.":
            "Порог пройден: новые запросы отклоняются, а начатая работа заморожена, пока лимит не восстановится.",
        "Last read {when}": "Данные на {when}",
        "Work stops at {session}% of the five-hour window or {week}% of the week — whichever comes first.":
            "Работа остановится на {session}% пятичасового лимита или на {week}% недельного — что наступит раньше.",
        "Work stops at {week}% of the week.": "Работа остановится на {week}% недельного лимита.",
        "Work stops at {session}% of the five-hour window.":
            "Работа остановится на {session}% пятичасового лимита.",
        "Set in the add-on's configuration.": "Задаётся в настройках дополнения.",
        "Running {binary}": "Программа: {binary}",
        "Not installed yet.": "Ещё не установлен.",
        "Sign in":
            "Войти",
        "Agents":
            "Агенты",
        "Which agents do you want?":
            "Какие агенты вам нужны?",
        "Tick one or several: each is downloaded at once. Then press Sign in beside it. You can come back here at any time.":
            "Отметьте одного или нескольких: каждый сразу начнёт скачиваться. Потом нажмите рядом с ним «Войти». Вернуться сюда можно в любой момент.",
        "They work side by side, and none can open another's files. One that is switched off keeps its sign-in, settings and conversations for when it is wanted again.":
            "Агенты работают одновременно, и ни один не может открыть файлы другого. У выключенного сохраняются вход, настройки и разговоры: они пригодятся, если включить его снова.",
        "Done":
            "Готово",
        "Set up agents…":
            "Настроить агентов…",
        "Downloading…":
            "Скачивается…",
        "Could not be downloaded, and is tried again in a few minutes: {error}":
            "Не удалось скачать, через несколько минут будет новая попытка: {error}",
        "Waiting for the download":
            "Ждёт скачивания",
        "Ready, version {version}":
            "Готов, версия {version}",
        "Downloaded; now sign in":
            "Скачан, осталось войти",
        "Sign in to {name}":
            "Войти в {name}",
        "This agent does not say how much of its plan is used, so nothing stops its work.":
            "Этот агент не сообщает, сколько израсходовано, поэтому по лимиту его работа не останавливается.",
        "Left on the balance: {sum}.": "Остаток на балансе: {sum}.",
        "Given by the service, besides: {sum}.": "Ещё бонусных: {sum}.",
        "This agent is paid by use, and nothing here stops its work before the balance runs out.":
            "Оплата по расходу: дополнение не остановит работу, пока баланс не кончится.",
        // What each agent says of itself.
        "Google. A Google account; the free plan will do.":
            "Google. Нужен аккаунт Google, хватит и бесплатного тарифа.",
        "Anthropic. A Claude plan or an API key.":
            "Anthropic. Нужна подписка Claude или ключ API.",
        "OpenAI. A ChatGPT plan or an API key.":
            "OpenAI. Нужна подписка ChatGPT или ключ API.",
        "DeepSeek's own Harness. An account or an API key, paid by use.":
            "Собственная программа DeepSeek, Harness. Нужен аккаунт или ключ API, оплата по расходу.",
        "Moonshot AI. A Kimi account with a plan.":
            "Moonshot AI. Нужен аккаунт Kimi с тарифом.",
        "Alibaba. A Qwen plan, or an API key of any service like OpenAI's.":
            "Alibaba. Нужен тариф Qwen или ключ API любого сервиса, совместимого с OpenAI.",
    },
};
