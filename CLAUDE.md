@README.md

# Working in this repository

1. Read this file, the `CLAUDE.md` of the package you work in, and your task in `docs/PROGRESS.md`.
2. Edit only the paths your task owns.
3. Update the docs in the same pull request: your task's status, your *Task notes* section, and
   `docs/API.md` if the contract changed. A task is not done before that.
4. If a shared section is wrong, say so in the pull request instead of editing it. T8 merges these
   corrections.
5. Never commit secrets. `.env` files are ignored; only `.env.example` is tracked.

## Where things are written

Each fact has one home. Link to it instead of repeating it.

| Home | Holds |
|---|---|
| `README.md` files | What it is and how to run it, for people |
| `CLAUDE.md` files | Rules for changing the code. Each includes its README |
| `docs/DEVELOPMENT.md` | How to run, debug and check both apps together |
| `docs/DEPLOYMENT.md` | How to put the site online, update and protect it |
| `docs/API.md` | How the API behaves |
| `docs/FUNCTIONAL.md` | How the screens behave |
| `docs/ARCHITECTURE.md` | How the parts fit together, hosting, decisions |
| `docs/PROGRESS.md` | Goal, tasks and status |
| `docs/db_schema.dbml` | Tables and columns |
| `docs/OPEN_DATA_FEEDBACK.md` | Problems in the city's datasets, in German for the data provider |

Write facts and rules, not the story behind them, and keep it short.

## Conventions

- Coordinates are `[longitude, latitude]`, except the API's `user_location`.
- An API change updates the backend, `docs/API.md` and the generated web types together.
- Unsupported features stay visible and send no request.
- Interface text is in German and English. Dataset text stays in German as published. Code and docs
  are in English.
