import fs from "node:fs";

// 1. In your existing /api/upload handler:
// Make sure multer / upload validation allows image MIME types and sets kind = "image"
// when req.body.kind === "image", and saves { id, path, mimeType, kind: "image", name }.

// 2. Add /api/dream-image route:
app.post("/api/dream-image", async (req, res) => {
  try {
    const apiKey = process.env.GEMINI_API_KEY;
    if (!apiKey) {
      return res.status(500).json({ error: "GEMINI_API_KEY is missing on the server." });
    }

    const { prompt, style, aspectRatio, quality, mode, sourceId } = req.body || {};
    if (!prompt || !String(prompt).trim()) {
      return res.status(400).json({ error: "Prompt is required." });
    }

    const finalPrompt = [
      String(prompt).trim(),
      mode ? `Mode: ${mode}.` : "",
      style ? `Style: ${style}.` : "",
      quality ? `Quality: ${quality}.` : "",
      "Return the resulting image cleanly."
    ].filter(Boolean).join(" ");

    const parts = [];

    if (sourceId) {
      // Replace getSourceById(sourceId) with your server's uploaded-file lookup function
      const src = typeof getSourceById === "function" ? await getSourceById(sourceId) : null;
      if (!src || !src.path || !fs.existsSync(src.path)) {
        return res.status(400).json({ error: "Uploaded image not found on server. Re-upload the image." });
      }
      const mimeType = src.mimeType || "image/png";
      parts.push({
        inlineData: {
          mimeType,
          data: fs.readFileSync(src.path).toString("base64")
        }
      });
    }

    parts.push({ text: finalPrompt });

    const model = "gemini-2.5-flash-image";
    const url = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(apiKey)}`;

    const aiRes = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        contents: [{ role: "user", parts }],
        generationConfig: {
          responseModalities: ["IMAGE", "TEXT"],
          imageConfig: aspectRatio ? { aspectRatio } : undefined
        }
      })
    });

    const data = await aiRes.json();
    if (!aiRes.ok) {
      return res.status(aiRes.status).json({
        error: data?.error?.message || "Gemini image request failed."
      });
    }

    const imgPart = data?.candidates?.[0]?.content?.parts?.find(p => p.inlineData?.data);
    if (!imgPart) {
      return res.status(502).json({ error: "No image was returned by the model." });
    }

    const mimeType = imgPart.inlineData.mimeType || "image/png";
    const ext = mimeType.split("/")[1]?.split("+")[0] || "png";

    return res.json({
      mimeType,
      dataUrl: `data:${mimeType};base64,${imgPart.inlineData.data}`,
      fileName: `dream-image-${Date.now()}.${ext}`
    });
  } catch (err) {
    return res.status(500).json({ error: err.message || "Dream Image server error." });
  }
});