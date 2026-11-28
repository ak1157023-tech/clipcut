import fs from "node:fs";

app.post("/api/dream-image", async (req, res) => {
  try {
    const apiKey = process.env.GEMINI_API_KEY;
    if (!apiKey) {
      return res.status(500).json({ error: "Server-e GEMINI_API_KEY set kora hoyni." });
    }

    const { prompt, style, aspectRatio, quality, mode, sourceId } = req.body || {};
    if (!prompt || !String(prompt).trim()) {
      return res.status(400).json({ error: "Prompt likhun." });
    }

    const finalPrompt = [
      String(prompt).trim(),
      mode ? `Mode: ${mode}.` : "",
      style ? `Style: ${style}.` : "",
      quality ? `Quality: ${quality}.` : "",
      "Clean, high-detail image output din."
    ].filter(Boolean).join(" ");

    const parts = [];

    if (sourceId) {
      // Apnar server-er uploaded source lookup function-er sathe milan
      const src = typeof getSourceById === "function" ? await getSourceById(sourceId) : null;
      if (!src || !src.path || !fs.existsSync(src.path)) {
        return res.status(400).json({ error: "Upload kora pic server-e pawa jayni. Abar upload korun." });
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
    const endpoint = `https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent?key=${encodeURIComponent(apiKey)}`;

    const aiRes = await fetch(endpoint, {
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
        error: data?.error?.message || "Gemini API theke error eseche."
      });
    }

    const imgPart = data?.candidates?.[0]?.content?.parts?.find(p => p.inlineData?.data);
    if (!imgPart) {
      return res.status(502).json({ error: "Model kono chobi ferot dey ni. Prompt onno vabe likhe try korun." });
    }

    const mimeType = imgPart.inlineData.mimeType || "image/png";
    const ext = mimeType.split("/")[1]?.split("+")[0] || "png";

    return res.json({
      mimeType,
      dataUrl: `data:${mimeType};base64,${imgPart.inlineData.data}`,
      fileName: `dream-image-${Date.now()}.${ext}`
    });
  } catch (err) {
    return res.status(500).json({ error: err.message || "Server error." });
  }
});