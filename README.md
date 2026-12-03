# Orbit Agents

A desktop app that finds research programs (NSF REUs) that fit you and helps you apply to REUs, internships and scholarships. Upload your resume, choose an AI model, and a small crew of agents does the searching and drafting. You review everything before anything is sent.

| Agent | What it does |
|---|---|
| REU Scanner | Pulls every active NSF "REU Site" from NSF's public Awards API and ranks them against your resume and profile. |
| Internship Finder | Downloads the [Simplify internship list](https://github.com/SimplifyJobs/Summer2026-Internships) (community-maintained, updated daily), keeps open US roles for undergraduates, and ranks them against your resume. Closed listings drop off on the next scan. |
| Scholarship Finder | Ranks a checked list of well-known national scholarships (Goldwater, SMART, Hollings, CyberCorps and more), plus your school's own when it's listed, against your profile. Each links to the official page. |
| REU / Internship / Scholarship Appliers | Draft a tailored application packet (statement, short answers, checklist, what you still need to supply) into **Review**. |

| Your agents | Agents you create. Give one a task and it answers, or splits the task across subagents it creates, then combines their results. |

**Nothing is submitted automatically.** You edit and approve each draft, then submit it yourself on the program's site.

## Download

Get the latest installer for Windows or macOS, and the Android app, from **[Releases](../../releases/latest)**.

## Install the desktop app (Windows)

1. Open the repo's **Releases** page and download `Orbit Agents Setup x.y.z.exe`. Every push also builds the installer: see the **Actions** tab, then the latest run, then **Artifacts**.
2. Run the installer. Windows SmartScreen may warn you because the app isn't code-signed. Click **More info**, then **Run anyway**.
3. Open **Orbit Agents** from the Start menu and go to **Settings**:
   1. **Upload your resume (PDF).** The AI reads it and fills in your profile.
   2. **Choose an AI model.** The free options come first: Google Gemini (sign in with your Google account at AI Studio and create a key), Groq, OpenRouter free models, or Ollama on your own computer. You can also paste a Claude or OpenAI API key. Press **Test connection** to check it works.
   3. **Check your profile.** Fix anything wrong and set your citizenship, since most REUs require US citizenship or permanent residency.

Your files stay in `Documents\Orbit Agents` on your computer. The only exception is what the AI model you choose reads.

Close the window, or press **Shut down**, to stop everything.

## Install the desktop app (macOS)

1. From **Releases**, download the `.dmg` for your Mac: `mac-arm64` for Apple Silicon (M1 or newer), `mac-x64` for Intel. To check, open the Apple menu, then **About This Mac**, and look at **Chip** (Apple) or **Processor** (Intel).
2. Open the `.dmg` and drag **Orbit Agents** into **Applications**.
3. The app isn't notarized by Apple, so the first launch is blocked with "Apple could not verify…". Click **Done**, open **System Settings**, then **Privacy & Security**, scroll down and click **Open Anyway** next to Orbit Agents, and confirm. You only do this once.
   If you prefer Terminal: `xattr -dr com.apple.quarantine "/Applications/Orbit Agents.app"`.
4. Allow access to your Documents folder when asked. Your files stay in `~/Documents/Orbit Agents`.

## Android app (phone companion)

The Android app is a remote control for Orbit running on your PC. Your agents, model keys and files stay on the PC; the phone shows the same station over your Wi-Fi.

1. On the PC, open **Settings → Phone access** and press **Turn on**. If Windows asks, allow access on **Private networks**.
2. Download `OrbitAgents-Android.apk` from Releases (or the **OrbitAgents-Android** artifact of the latest Actions run) and open it on your phone. Android will ask you to allow installing apps from your browser or files app.
3. Enter the address and code shown on the PC. Use the **⋮** menu to reload or change PCs.

Your phone and PC must be on the same Wi-Fi. Away from home, install [Tailscale](https://tailscale.com) (free) on both and use the PC's Tailscale address. The connection is plain HTTP, so on shared networks (campus Wi-Fi) prefer Tailscale, which encrypts it. **New code** unpairs every phone; **Turn off** locks them out at once. No app? Open the link shown in Settings in your phone's browser.

The APK is signed with a CI debug key that changes between builds, so to update you may need to uninstall the old version first.

## Models

Choose a model in the Settings tab. These are the matching `settings.env` values:

| Provider | Settings |
|---|---|
| Claude | `LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY=...` (optional `LLM_MODEL`, default `claude-opus-5-5`) |
| OpenAI | `LLM_PROVIDER=openai`, `LLM_API_KEY=...`, `LLM_MODEL=gpt-5` |
| Ollama (local, free) | `LLM_PROVIDER=openai`, `LLM_BASE_URL=http://localhost:11434/v1`, `LLM_MODEL=llama3.1` |
| Google Gemini (free tier) | `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...` (optional `LLM_MODEL`, default `gemini-flash-latest`) |
| Groq (free tier) | `LLM_PROVIDER=groq`, `GROQ_API_KEY=...` (default `llama-3.3-70b-versatile`) |
| OpenRouter (free models) | `LLM_PROVIDER=openrouter`, `OPENROUTER_API_KEY=...` (pick a model ending in `:free`) |
| LM Studio or another service | `LLM_PROVIDER=openai` + that service's OpenAI-compatible `LLM_BASE_URL`, key and model |
| No model | `LLM_PROVIDER=none` (the scanner ranks by keywords only, and drafting is off) |

**Why not the free ChatGPT or Claude website?** Those are chat websites, not APIs, and their terms don't allow other apps to drive them. Gemini, Groq and OpenRouter give you a real free API key instead.

**Backup models.** Free tiers limit how many requests you can make per minute and per day. When the main model hits its limit (or the service is down), the app moves on to a backup and rests the limited model for 10 minutes. By default the backups are the other free services you saved keys for, but only when your main model is itself a free cloud service: if you chose Ollama or a paid model, nothing is sent to another company unless you list it. Set your own list in Settings (`LLM_FALLBACKS=groq:llama-3.3-70b-versatile, ollama:llama3.1`) or turn it off (`LLM_FALLBACKS=off`). A wrong key or a refusal is never hidden by switching models. An agent with its own model falls back to the Settings model.

## Using it

In **Outputs**, press **Find REUs**, **Find internships** or **Find scholarships** (or open that agent in the Station graph and press **Run scan**). Results appear in **Outputs**, best fit first. Press **Draft application** on a result, and the draft goes to **Review**. The button then turns green and reads **Up for Review**. To add internships or scholarships, go to Outputs → Add and paste in the posting and its essay prompts.

## Your agent tree

The **Station** tab shows every agent as a node in a graph, like Obsidian's graph view. Drag nodes, scroll to zoom, drag the background to pan, and click a node to open it. From a node's panel you can:

- **Add a subagent** with a name, a role, optional instructions, a model and a budget.
- **Give it a task.** The agent answers, or splits the work across up to 4 subagents and combines their results.

Limits keep the tree from growing forever. Agents nest at most 3 levels deep, each agent has at most 6 subagents, and each one has a **budget** of model calls. A subagent's budget comes out of its parent's, and removing an agent returns what it didn't spend.

Each agent can use its own model, written as `provider:model`. Leave it blank to use the model from Settings.

| Model | Cost | Key |
|---|---|---|
| `ollama:llama3.1` | Free, runs on your computer | none |
| `groq:llama-3.3-70b-versatile` | Free tier | Settings → Free model keys |
| `gemini:gemini-flash-latest` | Free tier | Settings → Free model keys |
| `openrouter:meta-llama/llama-3.3-70b-instruct:free` | Free models | Settings → Free model keys |
| `claude:claude-opus-5-5`, `openai:gpt-5` | Paid | Claude key in Settings, or the OpenAI key field |

Agents only think and write. They have no tools that browse, buy, send or submit anything.

## Development

```bash
python -m venv .venv && .venv\Scripts\activate     # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pytest
python launcher.py                 # browser mode, using files in this folder
cd desktop && npm install && npm start   # desktop window, using your system Python
```

`.github/workflows/build.yml` builds the Windows installer and two macOS disk images (Apple Silicon and Intel), each on its own GitHub runner, plus the Android APK (`android/`, a single-activity WebView app; `cd android && gradle testDebugUnitTest assembleDebug` with the Android SDK installed). It packages the Python backend with PyInstaller and the desktop shell with electron-builder. To publish a release, bump `version` in `desktop/package.json` and push to `main`. The workflow then creates the release and attaches the installers and APK, using `RELEASE_NOTES.md` as the notes.

## Notes

- There's no free, open scholarship database, and AI models make up scholarships when asked to find them. So the Scholarship Finder ranks a curated list in `app/data/scholarships.json`. Pull requests that add well-known awards (with official links) are welcome.
- Internship listings include only the title, company, location and dates. Before drafting, paste the full posting via Outputs → Add, so the cover letter can match it.

- NSF award records don't include application deadlines. Each REU result links to the site URL found in its abstract, or to the NSF award page when there isn't one. Most REU deadlines fall between January and March.
- NSF's REU directory page blocks automated access in its robots.txt, so the scanner uses the official API instead.
- Your data stays on your computer. `profile.json`, `settings.env` (which can hold API keys) and your resume are git-ignored, so they are never pushed.

## Tests

```bash
pytest
```
