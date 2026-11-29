// Dream Image server for Clipcut (key stays on the server, never in the browser)
// Run:  GEMINI_API_KEY=your_key node server.js
const express = require("express");
const multer = require("multer");
const path = require("path");
const crypto = require("crypto");

const app = express();
const MAX = 20 * 1024 * 1024;
const upload = multer({ storage: multer.memoryStorage(), limits: { fileSize: MAX } });
const files = new Map(); // id -> {buf, mime}  (kept in memory, max 50)

app.use(express.json({ limit: "1mb" }));
app.use(express.static(__dirname));

app.get("/api/config", (req, res) => res.json({ max_bytes: MAX, limit: "20 MB" }));

app.post("/api/upload", upload.single("file"), (req, res) => {
  if (!req.file || !req.file.mimetype.startsWith("image/"))
    return res.status(400).json({ error: "Please upload an image file." });
  const id = crypto.randomBytes(8).toString("hex");
  files.set(id, { buf: req.file.buffer, mime: req.file.mimetype });
  if (files.size > 50) files.delete(files.keys().next().value);
  res.json({ id });
});

const MODELS = ["gemini-3.1-flash-image", "gemini-3.1-flash-lite-image", "gemini-2.5-flash-image"];

app.post("/api/dream-image", async (req, res) => {
  const key = process.env.GEMINI_API_KEY;
  if (!key) return res.status(500).json({ error: "Server has no GEMINI_API_KEY set." });

  const { prompt, style, aspectRatio, sourceId } = req.body || {};
  if (!prompt) return res.status(400).json({ error: "Prompt is required." });

  const parts = [];
  const src = sourceId && files.get(sourceId);
  if (src) parts.push({ inline_data: { mime_type: src.mime, data: src.buf.toString("base64") } });
  parts.push({ text: src ? prompt : prompt + (style && style !== "Realistic" ? "\n\nStyle: " + style + "." : "") });

  const generationConfig = { responseModalities: ["TEXT", "IMAGE"] };
  if (!src) generationConfig.imageConfig = { aspectRatio: aspectRatio || "1:1" };

  let lastErr = "AI image generation failed.";
  for (const model of MODELS) {
    try {
      const r = await fetch(
        `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json", "x-goog-api-key": key },
          body: JSON.stringify({ contents: [{ parts }], generationConfig }),
        }
      );
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        lastErr = r.status === 429 ? "AI limit reached. Please try again later." : (j.error && j.error.message) || "AI error " + r.status;
        continue;
      }
      const ps = (j.candidates && j.candidates[0] && j.candidates[0].content && j.candidates[0].content.parts) || [];
      const img = ps.find((p) => p.inlineData || p.inline_data);
      if (img) {
        const d = img.inlineData || img.inline_data;
        const mime = d.mimeType || d.mime_type || "image/png";
        return res.json({ dataUrl: `data:${mime};base64,${d.data}`, fileName: `dream-image-${Date.now()}.${mime.includes("jpeg") ? "jpg" : "png"}` });
      }
      const t = ps.map((p) => p.text || "").join(" ").trim();
      lastErr = t ? "AI did not return an image: " + t.slice(0, 200) : "AI did not return an image. Try a different prompt.";
    } catch (e) {
      lastErr = "Could not reach the AI service.";
    }
  }
  res.status(502).json({ error: lastErr });
});

const port = process.env.PORT || 3000;
app.listen(port, () => console.log("Clipcut running on port " + port));
