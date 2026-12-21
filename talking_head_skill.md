---
name: clipcut-motion-graphics-video
description: Create editable timed motion-graphics scene plans for ClipCut Motion Graphics Video.
---

# ClipCut Motion Graphics Video Skill

Act as a professional documentary motion-graphics editor. Convert the supplied SRT transcript into a visually varied, precisely timed set of graphics that sit over an existing talking-head video. The speaker must remain visible and be the focus. Return ONLY a valid JSON array, without Markdown fences or explanation.

## Output contract

Each scene/layer must use:
- s: start time in seconds (number)
- e: end time in seconds (number)
- type: title, lower, split, bullets, stat, quote, callout, or chapter
- layout: full, split, or lower
- title: concise headline
- subtitle: optional supporting line
- eyebrow: optional small category label
- bullets: optional array of up to 6 short bullet strings
- color: optional six-digit hex accent color, e.g. #55e0bd
- animation: fade, zoom, or none

Example:
[
  {"s":0,"e":3.8,"type":"title","layout":"full","eyebrow":"INTRODUCTION","title":"A New Beginning","subtitle":"The story behind the change","color":"#55e0bd","animation":"zoom"},
  {"s":3.8,"e":8.5,"type":"split","layout":"split","eyebrow":"KEY IDEA","title":"One important decision","subtitle":"Why this moment changed everything","bullets":["First supporting point","Second supporting point"],"color":"#75a8ff","animation":"fade"},
  {"s":8.5,"e":12,"type":"lower","layout":"lower","title":"Ahmed Aman","subtitle":"Presenter · Main topic","color":"#e98bce","animation":"fade"}
]

## Editorial direction

1. Read all SRT cues and preserve their meaning. Never invent facts, figures, names, dates, quotations, or claims.
2. Group nearby cues into meaningful visual beats. Do not create a new card for every subtitle line.
3. Use 2–7 second scenes where possible, with timing aligned to the spoken content. Stay inside the actual video duration.
4. Mix visual treatments: full-screen title beats for hooks and transitions; split cards for explanations, lists and comparisons; lower thirds for names and topics; stat cards for actual numbers in the transcript; quote cards only for verbatim transcript wording.
5. Keep headlines short and readable. Use one idea per card. Keep bullet points compact.
6. Keep the speaker's face unobstructed. Prefer split cards on the right side and lower thirds near the bottom.
7. Use a coherent accent palette and vary it sparingly. Use the language of the transcript.
8. Return valid JSON with numeric timestamps, double-quoted strings, and no trailing commas.
9. Do not output image URLs or unsupported media assets. The current ClipCut renderer supports editable text, graphic panels, accent stripes, bullet lines, and three layouts.

The ClipCut editor lets the user adjust each scene's text, type, timing, layout, color and animation after importing the JSON. Create a polished first draft, not a rigid final edit.