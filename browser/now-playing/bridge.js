const destinations = new Map([
  ["https://www.youtube.com", "youtube"],
  ["https://music.youtube.com", "youtube-music"],
  ["https://open.spotify.com", "spotify-web"],
]);

const privateStorage = chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" });

chrome.action.onClicked.addListener(() => chrome.runtime.openOptionsPage());

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (sender.tab?.incognito || sender.frameId !== 0 || !sender.origin || !destinations.has(sender.origin)
      || sender.tab?.id === undefined) {
    return false;
  }
  if (message?.type === "paired") {
    pairingToken().then(token => reply({ paired: Boolean(token) }), () => reply({}));
  } else if (message?.type === "playback") {
    report(sender, message.media).then(reply, () => reply({}));
  } else {
    return false;
  }
  return true;
});

async function pairingToken() {
  await privateStorage;
  return (await chrome.storage.local.get("token")).token;
}

async function report(sender, media) {
  // Only the local desktop receives the title and current playback state.
  const token = await pairingToken();
  if (!token) return { unpaired: true };
  if (!media || !sender.origin || sender.tab?.id === undefined) return {};
  const response = await fetch("http://127.0.0.1:45891/playback", {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify({
      ...media,
      session: `${chrome.runtime.id}_${sender.tab.id}_${media.id}`,
      source: destinations.get(sender.origin),
    }),
    signal: AbortSignal.timeout(1400),
    cache: "no-store",
    credentials: "omit",
    redirect: "error",
  });
  return response.ok ? response.json() : {};
}
