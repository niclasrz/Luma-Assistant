const status = document.getElementById("status");
const input = document.getElementById("token");

chrome.storage.local.get("token").then(({ token }) => {
  status.textContent = token ? "A pairing code is saved on this device." : "No pairing code saved.";
});
document.querySelector("form").addEventListener("submit", async event => {
  event.preventDefault();
  const token = input.value.trim();
  if (!/^[A-Za-z0-9_-]{32}$/.test(token)) {
    status.textContent = "Copy the full pairing code from Luma Assistant.";
    return;
  }
  await chrome.storage.local.set({ token });
  input.value = "";
  status.textContent = "Pairing code saved. Play something in a supported tab to connect.";
});
document.getElementById("disconnect").addEventListener("click", async () => {
  await chrome.storage.local.remove("token");
  input.value = "";
  status.textContent = "Disconnected.";
});
