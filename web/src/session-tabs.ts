// Peers carry an invalidation only. The same-origin /api/auth/me response owns all identity state.
const topic = 'nas-panel:session-recheck:v1';
const pulse = 'recheck';
const pending = 'nas-panel:login-pending:v1';
const explicitLogout = 'nas-panel:manual-login:v1';

// UX hint only. Keep it in the initiating tab across reloads. It must never
// grant access, store an identity, or influence any server authorization.
export function tabLogoutPreference(win: Pick<Window, 'sessionStorage'>) {
  return {
    isSet() {
      try { return win.sessionStorage.getItem(explicitLogout) === '1'; } catch { return false; }
    },
    set(required: boolean) {
      try {
        if (required) win.sessionStorage.setItem(explicitLogout, '1');
        else win.sessionStorage.removeItem(explicitLogout);
      } catch { /* the current in-memory signed-out screen still works */ }
    },
  };
}


export function markPanelLogin(win: Window) {
  try { win.sessionStorage.setItem(pending, pulse); } catch { /* storage may be disabled */ }
}

export function bindSessionTabs(win: Window & typeof globalThis, recheck: () => void) {
  let channel: BroadcastChannel | undefined;
  let storage: Storage | undefined;
  try { if (win.BroadcastChannel) channel = new win.BroadcastChannel(topic); } catch { /* fallback */ }
  try { storage = win.localStorage; } catch { /* fallback on focus */ }
  const onMessage = (event: MessageEvent) => { if (event.data === pulse) recheck(); };
  const onStorage = (event: StorageEvent) => {
    if (storage && event.storageArea === storage && event.key === topic && event.newValue === pulse) recheck();
  };
  const onShow = (event: PageTransitionEvent) => { if (event.persisted) recheck(); };
  channel?.addEventListener('message', onMessage);
  win.addEventListener('storage', onStorage);
  win.addEventListener('pageshow', onShow);
  if (!channel && !storage) win.addEventListener('focus', recheck);

  function announce() {
    if (channel) {
      try { channel.postMessage(pulse); return; } catch { /* fallback */ }
    }
    try { storage?.setItem(topic, pulse); storage?.removeItem(topic); } catch { /* local session still works */ }
  }
  // OIDC has navigated away from the old page. Announce only a potential change, even on
  // a rejected callback (which clears the cookie). Never put an identity or URL in storage.
  try {
    if (win.sessionStorage.getItem(pending) === pulse) {
      win.sessionStorage.removeItem(pending);
      announce();
    }
  } catch { announce(); } // A fresh document may be an OIDC return; peer checks never echo.
  return {
    announce,
    dispose() {
      channel?.removeEventListener('message', onMessage);
      channel?.close();
      win.removeEventListener('storage', onStorage);
      win.removeEventListener('pageshow', onShow);
      win.removeEventListener('focus', recheck);
    },
  };
}
