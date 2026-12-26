# ClipCut – Motion Graphics Video v3.4 (setup guide)

Ei update e tomar **Motion Graphics Video** tool ta video r moto sundor hoy: rounded speaker frame, icon card, highlight word, lower-third, stat/bar/steps/timeline, 4 ta style, fade/slide animation, whoosh sound.
Tomar ager sob kichu (Gemini auto plan, ElevenLabs transcribe, `/motion-graphics-video` link, dashboard) ager moto-i kaj korbe.

## 0) v3.4: card timing aro nikhut (word-level sync)
Ager version card ke cue er shuru te boshato; kintu ekta cue 4-5 sec lomba, headline majhkhane bola hoy. Ekhon:
- ElevenLabs er **prottek shobdo er timestamp** use kore card ta thik oi shobdo bolar ~0.25 sec age e boshe. Auto Create e eta automatic.
- Nijer `.srt` dile shobdo gulo cue er moddhe okkhor onupate bhag kora hoy (cue-start er cheye onek kache, kintu ElevenLabs er moto nikhut noy).
- Status e dekhabe: "Timing: word-level (N/M matched to speech)". Jodi kono card er headline speech theke alada hoy (summary), seta cue-level e snap hoy.
- Tarpor o kichu ektu age/pore thakle Render panel er **Card timing shift** use koro (`-0.3` / `+0.3`).

## 0.1) v3.3: card timing speech er sathe milano
Test kore dekhechi: render pipeline nijei frame ar audio level e perfectly sync thake (25 / 29.97 / 60 fps source e). Shomossha chhilo AI plan: Gemini card er shomoy gol sonkhay (4s, 9s, 15s…) dito, tai card speech theke age/pore ashto.
Ekhon:
- Plan er por app **SRT er exact cue shomoy** er sathe card lock kore: card er headline kon cue te bola hoyeche seta khuje ber kore oi cue er start e card boshay (0.15 sec age theke, jate text bolar shomoy-i dekha jay).
- Animation ektu druto shuru hoy (text ager cheye ~0.17 sec age ashe).
- Prompt/Skill e stricter timing rule dewa hoyeche.
- Notun **"Card timing shift (seconds)"** box (Render panel e): sob card ekshathe shift kora jay. Card deri te ashle `-0.3`, age ashle `+0.3` dao.
- Timeline e kono card er Start/End nijer haate thik korle seta-i final thake.

## 0.0) v3.2: abar OOM crash er fix
Render er metrics e dekha gese memory 75 MB theke 30 sec e 470 MB e uthe server restart hoyechilo. Karon: ffmpeg `auto` thread use kore, Render host e core onek, tai ekta preview frame nilei 300+ MB lagchhilo (amar test e 1 thread = 76 MB, 32 thread = 347 MB). Ar preview ar render ekshathe cholchhilo.
Ekhon: ffmpeg er **prottek input e thread = 1**, preview/render ekshathe chole na (ekta cholle arekta opekkha kore), render er age auto-preview bondho, ar low-memory server e ultrafast encoder use hoy. Test e 720p render er peak memory ~216 MB.

## 0.1) v3.1 e ki thik hoyechilo (Render e crash hoyechilo)
- Tomar Render service e **RAM matro 512 MB**. Ager version e render cholar somoy memory sesh hoye server **OOM kill** hoto, tai "Video expired" / "Request failed" ashto.
- Ekhon render **alada process e** chole (crash korleo website mare na), ffmpeg er memory onek kom, ar 512 MB server e automatic **720p** e render hoy.
- **Vertical (9:16) video** ekhon natively support kore: output o vertical (720×1280 ba 1080×1920) hoy. Ager version shob kichu landscape e crop korto.
- Render cholar somoy "Exact card preview" thamiye rakha hoy (memory bachate); render shesh hole abar kaj kore.
- Full HD (1080p) chaile Render plan upgrade koro (1 GB+ RAM), tahole 1080p auto chalu hobe.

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
| `TH_FORCE_1080` | `1` dile kom RAM e o 1080p allow kore (crash hote pare) | Optional, dorkar nei |

Gemini busy (503) hole app nijei built-in planner diye cholbe, error diye atkabe na.

## 4) Kivabe use korbe
1. `https://tomar-site.onrender.com/` → **Motion Graphics Video** (ba direct `/motion-graphics-video`).
2. **Import video** e video dao.
3. Style bachao (Modern / Clean White / Dark Premium / Documentary).
4. **✨ Auto Create Video** chapo. App transcribe → plan → render kore dibe.
   - Prothome edit korte chaile **Plan only** chapo, scene gulo thik kore **Render & Download MP4** chapo.
   - Nijer SRT thakle "Use my own SRT" e dao; tahole transcribe skip hoy.
5. Timeline e kono card select korle **Exact card preview** e final design dekhte paro. Speaker mukh kete gele **Speaker framing** slider use koro.
6. 512 MB server e render **720p** e hoy (auto). Bhalo plan hole 1080p o pabe.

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
| "ran out of memory" message | 720p + Fast use koro; Full HD er jonno Render plan 1 GB+ RAM e upgrade koro |
| "A render is running. Previews are paused" | Render shesh howa porjonto opekkha koro (memory bachate) |
| Server restart hoye video muche gese | Video abar upload koro; 720p diye render koro |
| "ElevenLabs is not configured" | `ELEVENLABS_API_KEY` dao, ba `.srt` dao |
| Preview ashche na | Video upload shesh hoyeche kina dekho; page refresh koro |
| Card er upor speaker mukh kete jay | Speaker framing er left/right ar top/bottom slider din |

## 7) Local e chalate chaile
1. Python 3.12 + FFmpeg install koro (`ffmpeg -version` kaj korte hobe).
2. `pip install -r requirements.txt`
3. `python app.py` → `http://localhost:5000/motion-graphics-video`

Fonts: Hind Siliguri (SIL Open Font License).
