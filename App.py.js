$("#diFile").onchange = async e => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  if (!f.type.startsWith("image/")) return diSay("Please select a valid image file.", 1);
  if (C.max && f.size > C.max) return diSay('Failed: "' + f.name + '" exceeds the ' + C.limit + ' upload limit.', 1);
  diSay("");
  const localUrl = URL.createObjectURL(f);
  diSetRef({ id: null, name: f.name }, localUrl, f);
  diSetBusy(true, "Uploading reference image…");
  try {
    const fd = new FormData();
    fd.append("kind", "image");
    fd.append("file", f);
    const upRes = await fetch("/api/upload", { method: "POST", body: fd });
    const upJson = await upRes.json().catch(() => ({}));
    if (!upRes.ok) throw new Error(upJson.error || `Upload failed (${upRes.status}).`);
    DI.refId = upJson.id || null;
    $("#diRefInfo").textContent = f.name + (DI.refId ? " (ready for AI editing)" : " (uploaded)");
  } catch (err) {
    diSetRef(null, "", null);
    diSay(err.message || "Could not upload reference image.", 1);
  }
  diSetBusy(false);
};