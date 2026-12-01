# Git workflow Functional MVP

| Ветка | Назначение |
| --- | --- |
| `main` | Production. Ветка уже защищена правилами GitHub с обязательным PR и запретом удаления и force push. |
| `feature/functional-mvp` | Существующий закрытый стенд ревью. |
| `codex/*` и другие рабочие ветки | Разработка изменений и запросы на интеграцию. |

Изменения приложения принимаются на стенде ревью. Проверенный кандидат направляется PR в `main`. Перед merge сверяйте принятый функционал, правила синтетического доступа и job **Functional MVP tests**. Workflow проверяет форматирование, тесты с PostgreSQL и неизменность дерева прототипа. После merge тот же workflow проверяет фактический SHA из `main`.

Выкладка production происходит отдельным действием из этого SHA по [инструкции эксплуатации](mvp-operations.md). Render-сервис ревью остаётся привязан к своей ветке, релиз берётся из отдельного Blueprint.

Исторический процесс [API Prototype](https://github.com/uralmetal/cbt-therapy-assistent/blob/d2c39112f78cdf1f02bc381c2157567843e5241e/docs/technical/git-workflow.md) относится к завершённому этапу.
