async function refreshWaiting() {
  const el = document.getElementById("waiting");
  if (!el) return;
  try {
    const response = await fetch("/tickets/count", { credentials: "same-origin" });
    if (response.ok) el.textContent = (await response.json()).waiting;
  } catch (error) {
    el.textContent = "?";
  }
}
refreshWaiting();
setInterval(refreshWaiting, 30000);
