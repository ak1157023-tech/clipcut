# ClipCut – Motion Graphics Video v3 (setup guide)

Ei update e tomar **Motion Graphics Video** tool ta video r moto sundor hoy: rounded speaker frame, icon card, highlight word, lower-third, stat/bar/steps/timeline, 4 ta style, fade/slide animation, whoosh sound.
Tomar ager sob kichu (Gemini auto plan, ElevenLabs transcribe, `/motion-graphics-video` link, dashboard) ager moto-i kaj korbe.

## 1) Kon file gulo bodleche
| File | Ki hoyeche |
|---|---|
| `talking_head.py` | Replace: notun backend (plan, exact preview, background render + progress) |
| `talking_head.html` | Replace: notun editor page |
| `talking_head_skill.md` | Replace: notun scene format (Claude/Gemini er jonno) |
| `th_render.py` | **Notun**: card renderer |
| `fonts/` | **Notun folder**: Bengali font (Hind Siliguri, 4 ta .ttf) |
| `Dockerfile` | Replace: Bengali text shaping library add kora hoyeche |
| `requirements.txt` | Replace: `numpy` add kora hoyeche |

`app.py`, `index.html`, `sw.js`, icon, manifest: **kichu bodlay ni**.

## 2) GitHub e upload (shohoj upay)
1. Ei zip ta unzip koro.
2. GitHub e tomar `clipcut` repository kholo.
3. **Add file → Upload files** chapo.
4. Unzip kora folder er **bhitorer sob file ar `fonts` folder** drag kore drop koro. (Folder nijeke noy, tar bhitorer jinis.)
5. Niche **Commit changes** chapo. Same name er file replace hoye jabe.

> Note: `fonts` folder e 4 ta `.ttf` file thaka chai. Upload er por GitHub e `fonts/` kholo, 4 ta file dekhte pabe.

## 3) Render e deploy
1. Render dashboard → tomar ClipCut service.
2. Auto-Deploy on thakle commit korar por nijei build shuru hobe. Na hole **Manual Deploy → Deploy latest commit**.
3. Build e kichu minute lagbe. **Live** likha asha porjonto opekkha koro.
4. Service ta **Docker** hote hobe (tomar repo te Dockerfile ache, tai ager moto-i thakbe).

### Environment variables (Render → Environment)
Notun kono key **lagbe na**. Ja ache ta-i cholbe.
| Name | Kaj | Dorkar? |
|---|---|---|
| `ELEVENLABS_API_KEY` | Auto speech-to-text | Ache. Na thakle `.srt` file diye kaj hobe |
| `GEMINI_API_KEY` | AI scene plan | Ache. Na thakle built-in planner kaj korbe |
| `GEMINI_MODEL` | Gemini model nam | Optional (default `gemini-3.5-flash-lite`, tomar ager model) |
| `ANTHROPIC_API_KEY` | Claude diye plan | Optional |
| `PLAN_PROVIDER` | `gemini` ba `claude` force korte | Optional |
| `TH_THREADS` | ffmpeg thread (default 2) | Optional |
| `TH_MAX_BUILDS` | ekshathe koyta render (default 1) | Optional |

Gemini busy (503) hole app nijei built-in planner diye cholbe, error diye atkabe na.

## 4) Kivabe use korbe
1. `https://tomar-site.onrender.com/` → **Motion Graphics Video** (ba direct `/motion-graphics-video`).
2. **Import video** e video dao.
3. Style bachao (Modern / Clean White / Dark Premium / Documentary).
4. **✨ Auto Create Video** chapo. App transcribe → plan → render kore dibe.
   - Prothome edit korte chaile **Plan only** chapo, scene gulo thik kore **Render & Download MP4** chapo.
   - Nijer SRT thakle "Use my own SRT" e dao; tahole transcribe skip hoy.
5. Timeline e kono card select korle **Exact card preview** e final design dekhte paro. Speaker mukh kete gele **Speaker framing** slider use koro.
6. Prothom bar test e **720p + Fast** use koro; thik thakle 1080p.

### Scene layout
- `lower`: full video r niche headline
- `split`: speaker baye, text dane
- `split_right`: speaker dane, icon + text baye
- `full`: majhe boro card, chhoto speaker window

## 5) Claude.ai er Skill (optional)
Jodi Claude.ai theke JSON baanate chao: editor er **Download Claude Skill** diye notun skill ta Claude e upload koro (purono ta replace koro), tarpor JSON ta **Import JSON** e paste koro. Purono format er JSON o import hoy.

## 6) Somossha hole
| Somossha | Somadhan |
|---|---|
| Build fail hoy | Render → Logs dekho. `fonts/` folder upload hoyeche kina check koro |
| Bengali text vanga/ghar (□) | `fonts/` er 4 ta `.ttf` file ache kina dekho; Dockerfile replace hoyeche kina dekho |
| "Video expired" | Server restart/idle holo; video abar upload koro |
| Render onek slow | 720p + Fast use koro, ba Render plan upgrade koro (RAM/CPU) |
| Out of memory / render atke jay | Render er bhalo plan lagbe; `TH_THREADS=1` dite paro |
| "ElevenLabs is not configured" | `ELEVENLABS_API_KEY` dao, ba `.srt` dao |
| Preview ashche na | Video upload shesh hoyeche kina dekho; page refresh koro |
| Card er upor speaker mukh kete jay | Speaker framing er left/right ar top/bottom slider din |

## 7) Local e chalate chaile
1. Python 3.12 + FFmpeg install koro (`ffmpeg -version` kaj korte hobe).
2. `pip install -r requirements.txt`
3. `python app.py` → `http://localhost:5000/motion-graphics-video`

Fonts: Hind Siliguri (SIL Open Font License).
