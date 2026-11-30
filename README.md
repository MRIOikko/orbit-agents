# Orbit Agents

A local space-station dashboard for your AI agents. Each room is an agent. The tabs show its tasks, outputs, review queue and log.

| Agent | What it does |
|---|---|
| REU Scanner | Pulls every active NSF "REU Site" award from NSF's public Awards API and ranks them against your profile and resume. |
| REU / Internship / Scholarship Appliers | Draft a tailored application packet (statement, short answers, checklist, missing info) into **Review**. |

**Nothing is ever submitted automatically.** You edit and approve a draft, then submit it yourself on the program's site.

## Install the desktop app (Windows)

1. Open the repo's **Releases** page and download `Orbit Agents Setup x.y.z.exe`. Every push also builds the installer: see the **Actions** tab, then the latest run, then **Artifacts**.
2. Run the installer. Windows SmartScreen may warn you because the app isn't code-signed. Click **More info**, then **Run anyway**.
3. Open **Orbit Agents** from the Start menu. On first launch it creates `Documents\Orbit Agents`, which holds:
   - `profile.json`: your profile, which every agent reads
   - `resume.pdf`: your resume (put it here yourself)
   - `settings.env`: which model to use
   - `orbit.db` and `orbit.log`: your data and the troubleshooting log
4. Edit your profile and model in the app's **Settings** tab, and use **Open data folder** to drop in your resume.

Close the window, or press **Shut down**, to stop everything.

## Models

Put one of these in `settings.env`, or set it in the Settings tab:

| Provider | Settings |
|---|---|
| Claude (default) | `LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY=...` (optional `LLM_MODEL`, default `claude-opus-5-5`) |
| OpenAI | `LLM_PROVIDER=openai`, `LLM_API_KEY=...`, `LLM_MODEL=gpt-5` |
| Ollama (local, free) | `LLM_PROVIDER=openai`, `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=llama3.1` |
| Gemini, OpenRouter, LM Studio | `LLM_PROVIDER=openai` + that service's OpenAI-compatible `LLM_BASE_URL`, key and model |
| No model | `LLM_PROVIDER=none` (the scanner ranks by keywords only, and drafting is off) |

## Using it

Select **REU Scanner** and press **Run scan**. Results appear in **Outputs**. Press **Draft application** on a result, and the draft goes to **Review**. The button then turns green and reads **Up for Review**. To add internships or scholarships, go to Outputs → Add and paste in the posting and its essay prompts.

## Development

```bash
python -m venv .venv && .venv\Scripts\activate     # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pytest
python launcher.py                 # browser mode, using files in this folder
cd desktop && npm install && npm start   # desktop window, using your system Python
```

`.github/workflows/build.yml` builds the installer on Windows. It packages the Python backend with PyInstaller and the desktop shell with electron-builder. Push a tag such as `v0.1.1` to publish a release.

## Notes

- NSF award records don't include application deadlines. Each REU result links to the site URL found in its abstract, or to the NSF award page when there isn't one. Most REU deadlines fall between January and March.
- NSF's REU directory page blocks automated access in its robots.txt, so the scanner uses the official API instead.
- Your data stays on your computer. `profile.json`, `settings.env` (which can hold API keys) and your resume are git-ignored, so they are never pushed.

## Tests

```bash
pytest
```
