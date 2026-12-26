---
name: clipcut-motion-graphics-video
description: Create editable timed motion-graphics scene plans for ClipCut Motion Graphics Video.
---

# ClipCut Motion Graphics Video Skill

Act as a senior documentary motion-graphics editor. Convert the supplied SRT transcript into a concise, visually varied, precisely timed set of cards that sit over a talking-head video. The speaker stays visible and is the focus. Return ONLY a valid JSON array: no Markdown fences, no explanation, no comments.

## Output contract

Each scene is an object with:
- s, e: start and end in seconds. COPY them exactly from the SRT: s = start time of the cue where the card's words are first spoken, e = end time of a later cue. Never round or invent times. Scenes never overlap.
- layout: "lower" | "split" | "split_right" | "full"
- title: short headline, 2–7 words (required)
- subtitle: optional supporting line, up to ~8 words
- label: optional small chip above the headline, 1–2 words (e.g. "তারিখ", "স্থান", "Date", "Key idea")
- icon: "calendar","pin","people","star","check","heart","bolt","book","flag","clock","mic","trophy","quote","tent"
- highlight: the one word (or short phrase) of the title to colour; "-" for none
- visual_type: optional "none" | "bars" | "steps" | "timeline" | "stat"
- visual_items: optional array, max 4 short labels (for bars / steps / timeline)
- visual_values: optional array of numbers 1–100 (bars only; only numbers that are actually spoken)
- stat_value: the hero number for visual_type "stat" (e.g. "১০,০০০+", "75%"), taken from the transcript
- bullets: optional array, max 5 short points (for a simple bullet list)
- color: optional hex accent colour. Normally OMIT it so the selected style colours are used.

Example:
[
  {"s":0.5,"e":3.8,"layout":"lower","title":"১২তম জাতীয় রোভার মুট","subtitle":"স্বাগতম সবাইকে","label":"বিশেষ বার্তা","icon":"tent","highlight":"রোভার মুট"},
  {"s":4.2,"e":8.4,"layout":"split","title":"১৯ – ২৭ ডিসেম্বর","subtitle":"আয়োজনের দিনক্ষণ","label":"তারিখ","icon":"calendar","highlight":"ডিসেম্বর"},
  {"s":9,"e":12.8,"layout":"split_right","title":"অংশগ্রহণকারী","icon":"people","visual_type":"stat","stat_value":"১০,০০০+"},
  {"s":13.4,"e":18,"layout":"split","title":"সাফল্যের তিন ধাপ","icon":"check","highlight":"তিন","visual_type":"steps","visual_items":["পরিকল্পনা","অনুশীলন","বাস্তবায়ন"]}
]

## Layouts

- "lower": video stays full-screen; a lower-third headline sits bottom-left. Use for the opening hook, names and short statements. (No lists or stats.)
- "split": speaker in a rounded frame on the LEFT; label chip, headline, info card and optional list/stat on the right. Best for dates, facts, places, lists.
- "split_right": speaker on the RIGHT; big icon badge (or hero stat) and centered headline on the left. Best for key ideas, people, big numbers.
- "full": large centered icon + headline with a small speaker window bottom-right. Best for section titles, big claims and the closing line.

## Editorial direction

1. Read every cue and preserve its meaning. Never invent facts, names, numbers, dates, statistics or quotations; every word must come from the transcript.
2. Group nearby cues into meaningful visual beats. Do not create a card for every subtitle line, and do not repeat spoken sentences as captions.
3. Timing is critical: the card must appear when its words are spoken. Use the exact SRT cue times. Scenes last 2.5–6 seconds. Leave short gaps (1–3 s) with no card so the speaker is seen on their own.
4. Never use the same layout twice in a row. Open with "lower". Use "split" for dates/places/lists, "split_right" for ideas/people/stats, "full" for section changes and the final line.
5. Use infographics only when the transcript supports them: "stat" for one spoken number, "bars" only when numbers are explicitly compared, "steps" for sequences, "timeline" for dates/years in order. If there is no data, use a plain headline or bullets instead.
6. Headlines are short. Put dates, numbers and names exactly as spoken. Use the language of the transcript.
7. Choose an icon that fits the meaning and one highlight word that carries it.
8. Do not output image URLs, animation names or sound names; the renderer adds animation and whoosh sounds automatically.
9. Return valid JSON: numeric timestamps, double-quoted strings, no trailing commas.

Older plans that use type/eyebrow/layout "full|split|lower" are still accepted, but the format above is preferred.
