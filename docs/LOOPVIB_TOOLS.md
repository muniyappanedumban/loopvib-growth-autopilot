# LoopVib tools reused by the Autopilot (from the LoopVib code, 23 Dec 2026)

Free only; paid AI is locked off. Most tools are OFF until switched on in admin.

## 1. Models and engines
| What | Model / engine | Runs on | Used for |
|---|---|---|---|
| RAJI brain | Qwen 2.5 1.5B (options: Qwen 2.5 7B, Gemma 3 4B / 2 2B, Llama 3.2 1B/3B) | server (Ollama, CPU) | chat, writing, plans |
| RAJI offline | Qwen 2.5 1.5B | phone | RAJI without internet |
| Wake word | Vosk | phone | "Hello RAJI" |
| Speech to text | Whisper | server | captions, transcripts, dubbing |
| Text to speech | Piper | server | voice-over, dubbing |
| Translation | LibreTranslate (Argos) | server | posts, chats, subtitles |
| Text in photos | Tesseract (en, ta, hi) | server | bills, papers |
| Cut-out, erase | OpenCV | server | stickers, Magic Edit, ad pictures |
| Face follow | OpenCV tracking | server | Studio follow |
| Face lenses | phone face detector | phone | lenses |
| Sound clean-up | FFmpeg filters | server | Clear sound |
| Marketing server | qwen2.5 3B, moondream, nomic-embed-text, FFmpeg | RAJI server (AWS) | autopilot captions, replies, photo checks |

## 2. Making and social tools
- **Glow posts:** multi-photo posts, scheduling, 71 photo + 54 video looks, smart filters, lenses, stickers and store, meme maker, Magic Edit, translate, reposts, post cards, share page, drafts, voice caption, audio posts, trial posts.
- **Videos:** auto captions, auto dubbing, multi-track timeline, join, mix, green screen, slow motion, voice changer, Clear sound, duets, templates, sound library.
- **Studio:** projects, render, templates, effects, export to 4K / 2 h, converters, colour, shrink, smart edit plan, script/caption/title writer, two-camera cut, chapters, highlights, face follow.
- **Stories:** story maker, 60 s story video, photo to video (zoom and motion), 3D story, trip map, 3D city, route and life story, stickers, avatar maker.
- **Posters and ads:** design maker with PDF export, festival posters, Photo Maker themes, ad pictures and ad picture video, RAJI ad text, cross-promotion, shop banners.
- **RAJI:** captions, hashtags, titles, scripts, posts, editor guide, avatar clip, RAJI Vision, bill reader, wake word, outreach after approval.
- **Hush:** chat translate, picture polls, moods, RAJI in Hush.
- **Live:** Glow Live, scheduled live, shop live.

## 3. Built, waiting for a free model / picture server
Pictures from words, AI background removal, upscaling, AI thumbnails, object tags, AI music, voice clone, lip-sync, Magic Edit picture tools.

## 4. Not built (needs a GPU server, on hold)
AI image to video, AI video to video, AI text to video / image. Posting to outside apps: built here in the Autopilot, through official access only.

## Server setup needed
Studio render: FFmpeg. Captions: Whisper. Voice: Piper. Translation: LibreTranslate. RAJI server brain: Ollama. Live: a live-video server.

## Open points
No admin switch found for the Poster maker and Meme maker; Live switch names to confirm.
