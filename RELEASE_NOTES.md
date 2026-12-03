**Install:** download `Orbit.Agents.Setup.<version>.exe` below and run it. Windows SmartScreen may warn you because the app isn't code-signed. Click **More info**, then **Run anyway**. Then open **Settings** in the app to upload your resume and choose an AI model.

**New in 0.4.0**
- **Free AI models with your Google account:** choose *Free · Google Gemini* in Settings, press *Get a free key*, sign in with Google and paste the key. Groq and OpenRouter free models work the same way, and Ollama needs no account at all.
- **Test connection:** check the model works before running agents, with plain-English errors (bad key, rate limit, wrong model name).
- **Automatic backup models:** when a free model hits its rate limit, the app switches to your next free model instead of failing the run.
- **Android phone companion:** download `OrbitAgents-Android.apk` below and open it on your phone. Turn on **Settings → Phone access** on your PC and enter the address and code it shows. Everything still runs on your PC.

**What's included**
- **REU Scanner:** ranks every active NSF REU Site against your resume and profile.
- **REU, Internship and Scholarship Appliers:** draft applications into Review. Nothing is submitted for you.
- **Settings:** upload your resume (the AI fills in your profile), then choose Claude, OpenAI, Ollama or another OpenAI-compatible model.
- **Internship Finder (new in 0.3.0):** finds open US internships from the daily-updated Simplify list and ranks them against your resume.
- **Scholarship Finder (new in 0.3.0):** ranks well-known national scholarships, and your school's own, for you, with links to each official page.
- **Agent tree (0.2.0):** create your own agents and subagents from the Station graph. Give an agent a task and it can split the work across subagents (up to 3 levels, with a budget of model calls so the tree can't run away). Each agent can use its own model, including free ones from Ollama, Groq, Gemini or OpenRouter. Agents only research and write; nothing is sent or submitted for you.
- **Interactive graph:** drag nodes, scroll to zoom, and click a node to see its status, tasks and log.
