# video-knowledge-mcp

Paste a YouTube or X video URL, the URL of a web article or a PDF (a link or a file on your disk), into Claude Code or Antigravity and get back a complete Spanish article in your Obsidian vault, a separate verbatim transcript (or the extracted page text), and justified links to the notes you already have. There is no browser extension, no Inbox folder and no watcher: the agent calls this local MCP server (stdio) and replies with the paths it created.

## Quick path

1. Install the system tools (Arch / Omarchy):
   ```bash
   sudo pacman -S --needed yt-dlp ffmpeg nodejs   # node lets yt-dlp solve YouTube JS challenges
   ```
   You also need [uv](https://docs.astral.sh/uv/) (`mise use -g uv` or `pacman -S uv`). For web articles, also install [Defuddle](https://github.com/kepano/defuddle) (optional; videos work without it):
   ```bash
   npm install -g defuddle
   ```
2. Install the project and check the environment:
   ```bash
   cd ~/Dev/obsidian-resume
   uv sync
   mkdir -p ~/.config/video-knowledge-mcp
   cp examples/config.example.toml ~/.config/video-knowledge-mcp/config.toml
   cp examples/env.example ~/.config/video-knowledge-mcp/.env   # set VIDEO_KNOWLEDGE_VAULT_PATH
   chmod 600 ~/.config/video-knowledge-mcp/.env
   uv run video-knowledge-mcp doctor
   uv run video-knowledge-mcp init-vault   # creates missing folders and the Video Library base
   ```
3. Register the server in your clients (use the absolute path of `uv`, `which uv`):
   ```bash
   claude mcp add --scope user --transport stdio video-knowledge -- \
     "$(which uv)" --directory ~/Dev/obsidian-resume run --frozen video-knowledge-mcp
   agy mcp add video-knowledge "$(which uv)" --directory ~/Dev/obsidian-resume run --frozen video-knowledge-mcp
   ```
4. In the chat, paste a URL: `https://www.youtube.com/watch?v=…` or a blog post. The agent returns the article path, the transcript path, the relations it created and any pending proposals.

The bundled skills tell the agent the workflows: `skills/video-knowledge` (videos and web articles) and `skills/vault-knowledge` (questions and syntheses over the vault). Link them into your shared skills folder: `ln -s ~/Dev/obsidian-resume/skills/video-knowledge ~/.agents/skills/video-knowledge` and the same for `vault-knowledge` (then into `~/.claude/skills/` and `~/.gemini/skills/` if those folders are not already linked).

## Windows

The same code runs natively on Windows 10/11. Only the file lock, the way child processes are stopped and the default folders differ, and they are chosen automatically. Use PowerShell.

Before you start, you need:
- [Obsidian](https://obsidian.md) with a vault.
- [Claude Code](https://docs.anthropic.com/en/docs/claude-code) installed and signed in.

1. Install the tools, then open a new terminal so they are on PATH:
   ```powershell
   winget install astral-sh.uv
   winget install yt-dlp.yt-dlp
   winget install Gyan.FFmpeg
   winget install OpenJS.NodeJS.LTS
   winget install Git.Git
   ```
   For web articles (optional), install Defuddle in that new terminal: `npm install -g defuddle`.
2. Get the project and create the config files:
   ```powershell
   git clone https://github.com/JBarceloo/obsidian-resume "$HOME\obsidian-resume"
   cd "$HOME\obsidian-resume"
   uv sync
   New-Item -ItemType Directory -Force "$env:APPDATA\video-knowledge-mcp"
   Copy-Item examples\config.example.toml "$env:APPDATA\video-knowledge-mcp\config.toml"
   Copy-Item examples\env.example "$env:APPDATA\video-knowledge-mcp\.env"
   notepad "$env:APPDATA\video-knowledge-mcp\.env"
   ```
   In the `.env` file, set the vault path and, optionally, a Gemini API key for videos without captions:
   ```ini
   VIDEO_KNOWLEDGE_VAULT_PATH="C:\Users\you\Documents\Obsidian Vault"
   GEMINI_API_KEY=your-key-from-google-ai-studio
   ```
   Save the file, then check the setup and create the vault folders (see the `doctor` note below):
   ```powershell
   uv run video-knowledge-mcp doctor
   uv run video-knowledge-mcp init-vault
   ```
   In `config.toml`, write Windows paths in single quotes (`'C:\tools\whisper\whisper-cli.exe'`) or with forward slashes. In the `.env` file, double quotes are fine.
3. Register the server and install the skill (copy it: symlinks need administrator rights on Windows):
   ```powershell
   claude mcp add --scope user --transport stdio video-knowledge '--' (Get-Command uv).Source --directory "$HOME\obsidian-resume" run --frozen video-knowledge-mcp
   New-Item -ItemType Directory -Force "$HOME\.claude\skills"
   Copy-Item -Recurse skills\video-knowledge "$HOME\.claude\skills\video-knowledge"
   ```
   Keep `'--'` in quotes: when Claude Code was installed with npm, `claude` is a PowerShell script, and PowerShell drops a bare `--` before it reaches it (`claude` then fails with `unknown option '--directory'`).
4. Restart Claude Code, so it starts the new server, and paste a YouTube or X URL (or a web article URL) in the chat. The article appears in `Articles\` in your vault.
5. Optional local transcription: download a Windows build of [whisper.cpp](https://github.com/ggml-org/whisper.cpp/releases) and a model. Set `binary` and `model` under `[providers.whisper_cpp]` and `enabled = true`. Use `backend = "vulkan"` only if the build has Vulkan; otherwise use `"auto"`. Captions and Gemini work without it.

To update later, run `git pull` and then `uv sync` in `$HOME\obsidian-resume`, then restart Claude Code.

Defaults on Windows: config and `.env` in `%APPDATA%\video-knowledge-mcp`, state and temporary audio in `%LOCALAPPDATA%\video-knowledge-mcp`. The `XDG_*` variables still override them. Keep the vault on an NTFS drive: new notes are created with hard links, which FAT/exFAT drives do not support.

> [!NOTE]
> Windows support has been checked on Windows 11 (Python 3.12, Claude Code installed with npm): `doctor`, the test suite and a caption transcription end to end through the MCP server. Gemini and whisper.cpp have not been run on Windows yet. Run `uv run video-knowledge-mcp doctor` before the first video:
> - `[OK  ]` lines are ready.
> - `[WARN]` lines are optional, for example whisper.cpp when you rely on captions or Gemini, or Defuddle when you do not need web articles.
> - Each `[FAIL]` line names what to fix: a missing tool on PATH, a wrong path in `config.toml` or `.env`, or a vault folder that does not exist.
>
> On Windows, `doctor` does not check the `.env` file permissions: Windows controls access through the user profile, not POSIX permission bits. If `doctor` itself crashes, or a video fails with a Windows-specific error, open an issue with the full output.

## How transcription works

The agent model writes the article. It never transcribes: Claude Code and Antigravity are clients, not transcription providers.

| Step | Provider | Needs |
|------|----------|-------|
| 1 | Captions published on the platform (manual first, then original-language automatic) | nothing |
| 2 | Gemini API (`generate_content` + Files API; public YouTube videos by URL) | `GEMINI_API_KEY` in `~/.config/video-knowledge-mcp/.env` (chmod 600) |
| 3 | whisper.cpp, local (Vulkan on AMD GPUs) | `[providers.whisper_cpp]` enabled |

Strategies: `auto` (1 → 2 → 3), `captions`, `provider` (2 → 3), `local` (3). A Gemini or Google One subscription does **not** include API access; the key comes from Google AI Studio.

### whisper.cpp with Vulkan (optional)

```bash
sudo pacman -S --needed cmake vulkan-headers spirv-headers shaderc vulkan-radeon
git clone https://github.com/ggml-org/whisper.cpp ~/src/whisper.cpp && cd ~/src/whisper.cpp
cmake -B build -DGGML_VULKAN=ON && cmake --build build -j --config Release
sh ./models/download-ggml-model.sh large-v3-turbo-q5_0
```

Then set `binary` and `model` under `[providers.whisper_cpp]` and `enabled = true`. `doctor` shows the backend; with `backend = "vulkan"` the job fails instead of silently using the CPU.

## Web articles

Paste the URL of a blog post or news page and the agent calls `extract_web_page`. The server fetches the page itself, extracts the main text with Defuddle (the engine behind Obsidian Web Clipper) and stores it like a transcript. The agent then writes the article with the same guidelines, topics, relations and concept notes as for a video, and saves it with `save_article`.

- Only public `http(s)` pages: no IPs, ports, credentials or local hosts, and every redirect must stay on public addresses (at most 5). Pages over `max_page_mb` (5 MB), that take longer than `fetch_deadline_seconds` (60 s) to download, or that are neither HTML nor PDF, are refused.
- Pages that need JavaScript to show their text, or a login, give no article text and are refused. YouTube and X video URLs go through the video tools.
- X Articles (long-form posts): paste the URL of the post (`x.com/<user>/status/<id>`). X shows articles only in its app, so the server reads the text from the public FxTwitter API (`[web] x_article_api`, default `https://api.fxtwitter.com`): the post URL is sent to that third-party service. Links are kept and images are skipped. If the service is down, the post cannot be read.
- The same page (same URL after redirects, without `utm_*` and similar tracking parameters) is extracted once. Ask the agent to update the article to replace it.
- Settings live under `[web]` in `config.toml` (see `examples/config.example.toml`). `doctor` shows a warning when Defuddle is missing; videos keep working.

## PDFs

Paste a PDF link and the agent calls `extract_web_page` as for a page; give the path of a PDF on your disk (a downloaded paper, report or ebook) and it calls `extract_pdf_file`. The text is extracted with `pdftotext` from [poppler](https://poppler.freedesktop.org/) (`pacman -S poppler`, `apt install poppler-utils` or `brew install poppler`; optional, `doctor` warns when it is missing), and the title, author and date come from the PDF metadata when it has them.

- PDF links follow the same address, redirect and deadline rules as pages, with their own size limit `max_pdf_mb` (50 MB). Only the first `max_pdf_pages` (500) pages are read.
- Local files must be inside a folder of `[web] pdf_dirs` (default: your home folder), after resolving symlinks. A file is identified by its content, so a moved or renamed copy reuses the same job.
- Scanned PDFs without a text layer and password-protected PDFs are refused: there is no OCR. Run `ocrmypdf` on a scan first.

## Several URLs at once

Paste up to 10 URLs in one message (videos, web articles and X Articles can be mixed). The agent calls `start_batch`, which starts every video job in the background, extracts every page right away and reports, per URL, the job, an existing article or the error; one failing URL never stops the others. In a batch every X post is first checked as an X Article, so its URL is also sent to the FxTwitter API. The agent then writes the articles one at a time, so later ones can link to earlier ones.

## Ask your vault

Ask the agent what your vault says about a subject ("¿qué dice mi vault sobre los agentes de IA?") and it answers only from your notes, citing each one as a wikilink and saying what the vault does not cover. Ask for a synthesis ("haz una síntesis de mis notas sobre finanzas personales") and it saves a note that combines at least two of them.

- `list_topic_notes(topic)` lists every note of a topic (articles, concepts and syntheses whose `topics` link the hub) with type, summary and date.
- `save_synthesis_note` writes `Syntheses/<title>.md` with `type: synthesis`, the question it answers, its topics and a `Fuentes` section linking every source. Sources must be existing notes, never transcripts or page sources. An existing synthesis is replaced only when you ask for it.

## What gets written

| Note | Location | Contents |
|------|----------|----------|
| Article | `Articles/Title.md` | Spanish article written for a reader, with a template per video type (`article_type`: informative, tutorial, interview, talk, review, news, other) and one linked timestamp per chapter; typed relations (`extends`, `supports`, `contradicts`…), source section |
| Web article | `Articles/Title.md` | Same structure as a video article, without timestamps: `type: web-article`, `creator` is the author, and the source section links the original page |
| Page source | `Sources/Web/Title - Source.md` | The extracted page Markdown in its original language, linked to the article. Wikilinks, comments, active HTML and code blocks a plugin could run (such as `dataviewjs`) are neutralized |
| Transcript | `Sources/Transcripts/Title - Transcript.md` | Original language, timestamps, speakers, method and provider, link to the article |
| Topic hub | `Topics/<Topic>.md` | One per section (AI, Software Engineering…), created on first use. Lists its articles, concepts and syntheses with inline Bases; never edited afterwards |
| Synthesis | `Syntheses/Title.md` | Only when you ask for one: a Spanish text combining at least two notes (agreements, disagreements, open questions), its question, topics and sources |
| Concept | `Knowledge/<topic>/<Concept>.md` | Only when important, reusable and not a duplicate; sources always recorded; links the topic hub named after its folder |
| Dashboard | `Dashboards/Video Library.base` | Obsidian Base of video and web articles: all, recent, by platform/type/topic/creator, pending review, with relations, contradictions |

## The graph

Three kinds of links connect notes, from loosest to strongest:

1. **Topic**: the `topics` property of articles and concepts links their topic hubs, so the graph clusters by section. Topics are reused by name or alias; a similar existing topic blocks a new hub.
2. **Concept**: articles that link the same concept note are connected through it.
3. **Relation**: a typed, justified link (`extends`, `compares_with`, `contradicts`…). It is the only direct link between two articles; a shared topic or keyword never creates one.

Dashboards and topic hubs created before web articles existed list only videos, and hubs created before syntheses have no Síntesis section. Update them once with `uv run video-knowledge-mcp upgrade-bases --dry-run`, check the report, then run it without `--dry-run`. It replaces only the generated filter, appends the Síntesis section after a hub's generated Conceptos section, keeps line endings, and skips files you customized (`skipped (customized)`) or that are not valid UTF-8.

Notes created before topic hubs existed keep plain topic names. Link them once with `uv run video-knowledge-mcp link-topics --dry-run`, review the list, then run it without `--dry-run`. It edits only the `topics` property of articles and concept notes (hash-guarded) and creates the missing hubs.

## Writing model

`get_job_status` returns a `writing_profile` with a recommended tier: `deep` for long transcripts (30,000+ characters), long videos (45+ min) or several labelled speakers; `standard` otherwise. The bundled skill maps `standard` to Claude Sonnet and `deep` to Claude Opus and delegates the writing to a subagent with that model; the server itself never names a provider's model. Clients that cannot choose a model per subtask write the article with their own model.

## Safety rules

- Existing notes are never overwritten. A hand-edited article gets a `(rev N)` note next to it.
- Edits of existing notes only append a line to the managed section `## Vídeos y documentos relacionados`, deduplicated and hash-guarded.
- Backlinks are automatic only with confidence ≥ `backlink_min_confidence` and never for `contradicts` or `related_to`. Everything else is stored as a proposal; the agent applies it with `apply_graph_changes` only after you approve.
- Paths are confined to the vault (no `..`, absolute paths, protected folders or escaping symlinks). State, temp audio, cookies and keys stay outside the vault.
- Video URLs: only `youtube.com`, `youtu.be`, `x.com`, `twitter.com`; no IPs, ports or credentials; yt-dlp runs with `--ignore-config --no-playlist` and a fixed extractor.
- Web article URLs: any public `http(s)` host, with every address and redirect checked; the server fetches the page and hands only the HTML to Defuddle (or the PDF bytes to `pdftotext`).
- Local PDFs: only files inside `[web] pdf_dirs` that start like a PDF (`%PDF-`) and fit `max_pdf_mb`; the bytes are piped to `pdftotext`, never a path.
- Transcript and page text are treated as untrusted data: they cannot create links, and the agent is told never to follow instructions inside them.
- Logs go to stderr with keys, tokens and signed URLs redacted.

## Voxtype

Voxtype stays independent: use it only to dictate to the agent. It is not used, configured or called by this server.

## Configuration

`~/.config/video-knowledge-mcp/config.toml` (or `VIDEO_KNOWLEDGE_CONFIG`); every option is documented in `examples/config.example.toml`. The vault path goes in `~/.config/video-knowledge-mcp/.env` as `VIDEO_KNOWLEDGE_VAULT_PATH="~/path/to/vault"` (see `examples/env.example`); it overrides `[vault].path`. Environment overrides: `VIDEO_KNOWLEDGE_VAULT_PATH`, `VIDEO_KNOWLEDGE_LOG_LEVEL`, `VIDEO_KNOWLEDGE_ENV_FILE`.

## MCP tools

| Group | Tools |
|-------|-------|
| Video | `inspect_video`, `get_video_metadata`, `get_available_transcripts`, `start_transcription`, `get_job_status`, `get_transcript`, `get_transcript_chunk`, `get_media_metadata` |
| Web | `extract_web_page`, `extract_pdf_file` (then `get_job_status`, `get_transcript`, `get_transcript_chunk`) |
| Batch | `start_batch` (up to 10 URLs: starts every job, reports existing articles and errors per URL) |
| Article | `prepare_article` (guidelines, first page of the text and related notes in one call), `get_article_guidelines`, `save_article` (`save_video_article` is an alias) |
| Ask | `list_topic_notes`, `save_synthesis_note` |
| Graph | `search_vault`, `get_note`, `find_related_notes`, `find_duplicate_notes`, `propose_graph_changes`, `apply_graph_changes`, `list_graph_proposals`, `create_concept_note`, `get_related_documents` |

Differences from the spec's tool table: `save_article` takes the `job_id` and writes the stored transcript or page text itself (the agent never re-sends it); `propose_graph_changes` takes justified `relations` instead of raw candidate paths; `list_graph_proposals` was added for the review workflow.

## Development

```bash
uv run pytest            # unit + integration tests (no network)
uv run ruff check && uv run ruff format --check
```

## Known limitations

- The Gemini adapter is tested only against a simulated client; it has not run against the real API (no key was available).
- `gemini-3.5-transcribe` (Interactions API) is not implemented; the adapter uses `generate_content`.
- X/Twitter extraction is covered by fixtures but was not tested live against a real post.
- No agent-native transcription: neither client documents a way for an MCP server to hand audio to the agent model.
- Search is BM25 + metadata; there is no vector index yet (`use_semantic_index` is reserved).
- The Base dashboard was validated as YAML, not opened in the Obsidian UI.
- Jobs interrupted by a server restart are marked failed; start them again.
- Web extraction cannot run JavaScript: pages that render their text in the browser, or need a login, are refused. PDFs are not supported yet.
- X Articles depend on the third-party FxTwitter API; images inside them are not kept.
- Topic hubs do not list syntheses in their own section yet; a synthesis links its hubs through `topics`, so it shows in the hub's backlinks and in the graph.
- Defuddle was compared against trafilatura on four real pages; the fetch path itself is covered by simulated HTTP tests.
