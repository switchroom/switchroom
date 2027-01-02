# Camoufox on the Bot Desktop

Every agent container can run [Camoufox](https://github.com/daijro/camoucat), a Firefox build with
fingerprint protection, headed on its own Bot Desktop. Its makers renamed it Camoucat at version 159;
our paths, tools and settings keep the old name. Agents drive it with the official Nous
`camofox` plugin (`browser_navigate`, `browser_snapshot`, `browser_click`, `browser_type`, ...).
Chromium `browser_exec` stays installed as the backup and for CDP-only work (`cdp()`, PDF printing,
`browser_dialog`, Google sign-in mode). The two browsers do not share logins.

## What the image ships

| Piece | Where | Pin |
| --- | --- | --- |
| Bot Desktop (Xvnc, Xfce panel and window manager), Chromium, fonts, `en_AU.UTF-8` | apt layer in `Dockerfile` | Debian archive |
| Camoufox (Camoucat) 159.0-beta.54 | `/opt/camoufox` | `release/camoufox.lock.json`: asset id, size, sha256; Sigstore build attestation verified at bake time |
| camofox-browser 1.20.0 | `/opt/camofox-browser` | npm tarball integrity in the lock, `release/camofox-browser/package-lock.json`, three downstream patches |
| Service `camofox-browser` | s6 longrun, `docker/camofox-browser/service-run` | loopback `127.0.0.1:9377` |

camofox-browser 1.20.0 uses the maintainers' official `camoufox` npm package, stamped with browser
158.0.1-beta.41. The downstream patch `release/camofox-browser/official-camoufox.patch` swaps it for
`camoucat@0.5.13` (the same launcher under its new name, a wrapper of `camoucore@0.10.0`), which is
stamped with 159.0-beta.54. Once a camofox-browser release uses a 159 launcher, the patch and the
Dockerfile steps that apply it go away. Our earlier upstream offer
([jo-inc/camofox-browser#15715](https://github.com/jo-inc/camofox-browser/pull/15715)) was closed
unmerged. Fingerprints now come from data inside the launcher's dependencies (`browserforge-js`), so
the image no longer bakes a separate fpgen model.

Debian packages (the desktop, Chromium, fonts, runtime libraries) are not version-pinned: they come
from the digest-pinned parent's Debian release and are covered by the image scans, like the rest of
the apt layer. Everything fetched from outside Debian is pinned by digest.

## Version 159: the decision and how to go back

Every agent moves to Camoufox 159 (Ken, 28 December 2026, 15:57 Melbourne time), with upstream's stock
behaviour: on a machine that renders in software, an identity drawn then reports `llvmpipe` instead of
a drawn graphics card. The cost accepted on that date was that some sites might ask for a new sign-in.
Since 2 January 2027 the requirement is to stay up to date without resetting sign-ins where possible
(see the next section).

To go back to 158.0.1-beta.41, revert the change that introduced 159 (HF-1015) and let the image publish
and roll out as usual. That restores the browser pin (`release/camoufox.lock.json`), the `camoufox` npm
package and lockfile, the downstream patches, the Dockerfile steps and their checks; reverting only the
lock file is not enough, because the launcher package changed name. Saved logins and
`browser-fingerprint.json` stay on the profile volume. In a test on a throwaway profile with a local
site, a profile opened in 159 and then in 158 again was still signed in and had its old identity.

## 159.0-beta.54 and camofox-browser 1.20.0: keeping a saved identity

`browser-fingerprint.json` is the launcher's input, not the browser a site sees. Fonts, voices, media
devices and more are drawn from it on every launch, and `camoucore` 0.10.0 (was 0.8.3) draws them
differently: fonts, voices, media devices, cores, and for saved pixel ratios of 1.5 or more the screen
and window all changed. So the `stable-fingerprint` patch saves what a launch resolved to in
`browser-fingerprint.resolved.json` (0600) beside it, and hands it back to the launcher on every later
launch: fonts, voices, media devices, cores, CPU class, screen, window, pixel ratio and WebGL. User
agent, browser version and everything else tied to the engine are not saved.

`camoucore` 0.10.0 treats a GPU named in its config as a claim to hide and covers the canvas: every
`toDataURL`, `getImageData` and WebGL `readPixels` then returns random data. So the saved WebGL values
are handed back with `canvas_noise: false`.

A resolved file never stops a launch. It is written when it is missing, and resolved again when the
fingerprint file has changed (delete both to draw a new identity). A file that cannot be read, parsed
or used is left as it is: the launch goes ahead without it, logs a warning on every start, and what is
saved in it is not applied until someone repairs it. Only delete it to accept new values: after an
upgrade the old launcher's values cannot be computed again. A usable file with a damaged group of
values keeps the other groups and resolves that one again.

### Before upgrading an existing agent

Run this once per agent, **while it is still on the old image**. Without it the new image saves the
new launcher's values on its first launch, and the script then refuses to run.

```sh
host-root profile <name> -- sh -c 'cd /opt/camofox-browser && node --input-type=module -' \
  < scripts/camofox-save-identity.mjs
```

It backs the fingerprint file up to `browser-fingerprint.json.pre-upgrade`, computes the values with the
old launcher on a private X display the size of the Bot Desktop, writes
`browser-fingerprint.resolved.json`, and prints no file contents. It does not touch the running service
or cookies. To check: the last line names what was saved.

### What is not kept

- Text measured in the CJK Noto families has a different width: beta.54 ships more CJK font files.
- A page that quotes a generic family as a font name (`"serif"`, `"monospace"`) no longer finds it.
- The engine itself is newer, so anything read from it (not from the saved values) may differ.

The image smoke runs `scripts/camofox-identity-check.mjs`: it launches the synthetic identity in
`release/camofox-browser/identity-fixture` and fails when a signal differs from what the old stack
showed, or when canvas or WebGL pixels do not read back as drawn. On a browser bump, read the named signals; re-record (`--record`) only when the change is
accepted.

Going back is a revert of this change: the old stack ignores the resolved file and reads the same
fingerprint file again.

## The service

- Binds `127.0.0.1` only and requires the per-container access key in
  `<HERMES_HOME>/camofox-browser/access-key` (0600, created on first start by whichever side starts
  first). The `camoufox-desktop` plugin hands the same key to the `camofox` plugin.
- Opens Camoufox headed (`CAMOFOX_INTERACTIVE=desktop`) on the Bot Desktop's display, read from
  `<HERMES_HOME>/bot-desktop/env`. The server runs only while that display's X server is up: while
  the screen is stopped (idle-stop, or not yet started after a container start) the service waits,
  and it stops the server when the screen stops or comes back on another display. A camofox tool
  call starts the screen and waits for the server. A REST client outside Hermes (a CLI, a cron
  script) must start the screen first, or it gets connection refused.
- No telemetry: crash reports, Sentry and Prometheus are off, and so are the launcher's own anti-bot
  reports (`CAMOUCAT_TELEMETRY=0`); the default addon is not downloaded.
- Logins persist in `<HERMES_HOME>/camofox-browser/profiles`, on the profile volume, so they survive
  restarts and container recreates. camofox-browser writes them at a checkpoint: a graceful stop
  (SIGTERM), a session close, the hand-back checkpoint, and the plugin's periodic checkpoint
  below. A `kill -9`, an out-of-memory kill or a Bot Desktop stop (the browser dies with its
  display) loses changes since the last checkpoint.
- A save that stalls is abandoned after 10 s (`checkpoint-timeout.patch` sets camofox-browser's own
  limit, 30 s by default), and the hooks that run when a session closes after 15 s (35 s by default):
  the last good file stays, and the next request gets a fresh session from it. Changes made since
  that file are lost. A saved site whose local storage cannot be restored is dropped from the session
  (its cookies stay), so the next save no longer has that site's local storage. Playwright
  below 1.64 can stall like this on a site with a service worker
  ([jo-inc/camofox-browser#15584](https://github.com/jo-inc/camofox-browser/issues/15584)), and the
  `camoucat` package holds it below 1.63, so such a site can keep a session's later logins unsaved.
- The browser keeps one identity across restarts. camofox-browser draws a new random Camoufox
  fingerprint (user agent, screen, WebGL, fonts) on every launch, and Google refuses a restored
  session that arrives from a browser that looks like a different machine, so the plain sign-in page
  returns after every Bot Desktop idle-stop. The `stable-fingerprint` patch draws the fingerprint on
  the first launch, saves it to `<HERMES_HOME>/camofox-browser/browser-fingerprint.json` (0600,
  atomic write, beside `profiles/`) and feeds the same one into every later launch. One server drives
  one browser that every camofox user shares, so the identity belongs to the state directory, not to
  a user id. A missing or unusable file is replaced and logged, never fatal. An install older than
  this patch draws its fingerprint on its first launch after it, so a Google login made earlier needs
  one more sign-in. `CAMOFOX_FINGERPRINT_FILE` moves the file (or points several profiles at one
  identity); set it empty to get a new random fingerprint on every launch again. Idle-stop stays on.
  The resolved values beside it (above) keep what the launcher draws. The browser version comes from
  the release.
- The Camofox user id picks the browser profile (cookies, sign-ins). The browser tools take it from
  `CAMOFOX_USER_ID` (env or secret scope), else `browser.camofox.user_id`, else the shared default `hermes-agent`. When the
  default is in use the plugin logs one warning at start, and changes nothing: switching it would start a
  fresh profile and lose sign-ins. Set a per-agent value such as `<agent>-main` wherever agents share a
  Camofox.
- Graceful stop needs time on both sides. Inside the container s6 waits up to 50 s
  (`S6_SERVICES_GRACETIME`) and the server gives itself 40 s. Outside it, Docker's default stop
  timeout is 10 s before SIGKILL, so give the agent service `stop_grace_period: 60s` or more (the
  example compose files do). With the default 10 s, logins since the last checkpoint can be lost.
- If the state directory cannot be written (a read-only or not-yet-owned volume), the service waits
  30 s before s6 retries it, instead of restarting every second. An empty or short access key is
  replaced on the next start; the plugin picks the new key up on the next tool call.
- A session never expires on idleness, and a quiet tab stays open for 1 hour, long enough for a
  person to answer a handoff link (while they hold the screen the plugin keeps the tabs alive). When
  the last tab of a session closes, the server checkpoints and closes that session, and the browser
  shuts down once no session is left. The browser starts again on the next request (about 4 s).
  Measured: about 0.6 GB for the browser with a few light pages, plus about 0.2 GB per heavy news page, on top of
  about 0.15 GB for Node and 0.16 GB for the desktop.

## The plugins

`plugins/camofox` is the official plugin, vendored unmodified (`UPSTREAM.json`). `plugins/camoufox-desktop`
adds the Bot Desktop behaviour without patching it:

- While a human holds Take over, the camofox tools and `browser_vault` writes are refused, so the
  agent waits instead of typing over the human.
- A camofox call starts the screen when it is down (with `bot_desktop.auto_start`) and counts as
  desktop activity, so idle-stop does not close a window the agent is using. The hook waits at most
  15 s for the screen (Hermes fails a tool call closed when a hook overruns its 30 s limit); a slower
  start carries on in the background and the tool waits for the browser itself.
- The fence is checked when each call starts. A human who takes over during a call that has already
  started sees that one call finish; the next one is refused.
- The first turn after the human hands back is told so, and the cookies are checkpointed then.
- While the screen is in use (its `activity` stamp is under two intervals old), the agent's session
  is checkpointed every 5 minutes (`CAMOFOX_CHECKPOINT_SECONDS`, `0` turns it off), so idle-stop,
  which comes long after the last use, does not lose a login. One process per profile does this.
- If the lease cannot be read, or core has no Bot Desktop module, the camofox tools are refused (`screen_control_unknown`) rather than
  risk typing over a human; Chromium `browser_exec` still works.
- Password fields stay out of the model's context. The Camofox snapshot prints every input's value,
  and the camofox plugin only scrubs vault values and token-like text, so a password a human typed
  during Take over would otherwise show up in the next snapshot. After `browser_navigate`,
  `browser_snapshot`, `browser_console`, `browser_vision` and `browser_get_images`, the plugin asks
  the tab the output came from (the task's tracked tab, and the opener when the call followed a
  popup; every tab only when no tab is tracked) for the values of its password fields (`type=password`, or `autocomplete`
  `current-password` / `new-password`, including open shadow roots and same-origin frames) and
  removes them from the output and from the stored full-snapshot file. It fails closed: if the scan
  cannot run, every textbox value in the snapshot is masked and a `browser_console` result is
  withheld; if the page has a frame of another origin, textbox values inside the snapshot's iframe
  sections are masked, and on a later snapshot page (`offset`), which can start inside such a section, every
  textbox value is. This runs as `tool_execution` middleware (no hook timeout to fail open on).
  `scripts/camoufox-password-smoke.py` proves it on a live agent: a throwaway identity, a password
  typed with XTest key events on the Bot Desktop, then the three read tools through the real
  middleware chain (`--plugin-b64` tests a candidate before it is delivered).
- Tabs (HF-826). camofox-browser registers every `window.open` / `target=_blank` popup as a managed
  tab in the opener's tab group, but the camofox plugin tracks one tab per task and never moves to
  a popup. The plugin closes that gap without editing the vendored code:
  - Popup follow: around `browser_click`, `browser_press`, `browser_type`, `browser_console` and
    `browser_navigate` it diffs the group's tab list (a click, key press or script waits up to 0.5 s
    for a late popup) and moves the session onto the new tab; the result carries
    `popup_opened: {tab_id, url, opener_tab_id}`.
  - Hand-back: the session adopts the tab the human left visible and focused (else the newest
    visible one, else the group's newest), and the hand-back note says which URL the tools are now
    on. A Take over the agent was not waiting on is caught on its next camofox call; an input action
    whose ref came from the old tab is refused once (`tab_changed_after_takeover`).
  - `browser_tabs` (toolset `camofox`, so it is fenced during Take over) lists, switches and closes
    the task's own tabs: its userId and session-key group only. Its output is password-scrubbed.
  - Orphans and the idle reaper: the server closes a tab that has had no tool call for
    `TAB_INACTIVITY_MS` (1 h in this image, set by `service-run`; 5 min upstream), and the per-session
    tab cap refuses new tabs once reached. The password scrub now evaluates only the tracked tab, so
    an orphan's tool-call count stops moving and it can idle out. Because an hour is still long, agent popups the
    session no longer uses are also closed at the end of each turn (the tracked tab and its opener
    stay, a sign-in popup posts back to its opener; tabs a human opened stay; nothing is closed while
    the agent waits for a hand-back or a human holds the screen). When a session finalizes, its group's
    other untracked tabs close too. While a human holds the screen every tab of the agent's tracked
    groups is touched each minute (`CAMOFOX_KEEPALIVE_SECONDS`, `0` turns it off), so a Take over
    longer than the idle period cannot lose its tab.
  - Navigate returns at commit, so a JavaScript-heavy page can snapshot empty. When navigate reports
    0 elements the snapshot is re-read every 0.5 s until elements appear or it stops changing, for at
    most 10 s.
  - `screen_handoff action=link`: the reason names the browser and the live tab (`... in Camoufox
    (host/path)`, or Chromium after `browser_exec`), and the Camoufox tab is brought to front before
    the person takes over.
- A short system-prompt section steers the model: Camoufox first, Chromium for CDP-only jobs, a
  CAPTCHA or human-verification challenge is cleared by the agent itself (checkbox, Turnstile, press-and-hold, drag puzzles with `browser_drag`,
  "just a moment" waits; image or puzzle challenges get at most 2 tries with `browser_vision` and clicks
  (if it declines to give coordinates, `vision_analyze` on its `screenshot_path`)
  before a `screen_handoff` (reason "not cleared after up to 2 tries", or "puzzle challenge: vision model would not locate the pieces"), no paid solving service), the human is still needed for approvals, payments,
  irreversible actions, consent and secrets, and how to handle popups in each browser
  (`browser_tabs`; in `browser_exec`, `list_tabs()`, `switch_tab()` and `close_tab()`).
- `browser_click_at(x, y)` and `browser_drag(from_x, from_y, to_x, to_y)` act on viewport coordinates. They exist for
  challenge widgets that expose no ref in `browser_snapshot` (Turnstile, reCAPTCHA and hCaptcha checkboxes in
  cross-origin iframes) and for drag puzzles (hCaptcha drag-the-piece, sliders).
  Both send **real device input**: `trusted_input.py` runs in a short-lived child process and moves the pointer through
  the Bot Desktop X server's XTEST extension along an eased, slightly curved, jittered path (press and release are
  held like a hand). The viewport point is mapped to the screen with `window.mozInnerScreenX/Y`, and the tab is
  brought to the front first. If the display, the origin or the helper is unavailable, they fall back to the Camofox
  server's injected input (`/tabs/:id/click`, `/tabs/:id/drag`) and the result says `"input": "injected"` instead of
  `"device"`. Both are fenced while a human holds the screen. The dock at the bottom of the screen sits over the
  page, so a target under it cannot be hit.

  Why device input: Cloudflare's managed-challenge checkbox ("Verify you are human" on a "Just a moment..." page)
  ignores the mouse events Playwright injects into Firefox and never ticks, even though the events are trusted and
  reach the page. Measured on a live agent (8 Dec 2026), same browser, same home IP (a residential ISP),
  same fingerprint: injected clicks on nopecha.com/demo/cloudflare left the widget unchecked after 4 attempts with
  three click positions; one device click passed it in under 3 s. Chromium over CDP, also from that IP, passed after
  one click. So the block is on the input channel, not on the IP reputation or the Camoufox fingerprint (the
  fingerprint is coherent: timezone, locale and IP agree, headed, 1440x900 screen).
- On a fresh desktop the plugin uses Hermes’ seed-only mode to add the Camoufox icon before
  Xfce starts. If the desktop is already starting or seed-only mode is unavailable, the icon
  may appear on the next desktop start. The plugin never restarts the panel.
  The icon opens or raises the agent's own session (the same Camofox
  `userId` the agent uses), never a second browser.

Both plugins are mounted by the overlay; the bare image enables neither.

## Known limits

Measured on a live agent after the first rollout:

- A tab or window a human opens with Ctrl+T or Ctrl+N is outside the agent's cookie jar: it is a
  separate, empty browser context that is not checkpointed, and the agent cannot see it. Logins
  made there are lost. Use the dock icon, or links and popups from the agent's own pages (those are
  tracked and share the agent's logins).
- JavaScript dialogs (`alert`, `confirm`, `prompt`) are dismissed at once and never shown, even
  when a human clicks: `confirm()` returns false. A site that needs a confirmation cannot be
  completed in Camoufox; use Chromium `browser_exec` (`browser_dialog`).
- The window is a few pixels wider than the reported screen under the Xfce frame.
- `navigator.language` stayed `en-US` while `Intl` followed the container locale (`en_AU.UTF-8`)
  and time zone, an incoherence some bot checks look at. Since then `service-run` gives the browser
  the container's own pair, and the bake smoke checks `navigator.language` and the page's `Intl`
  time zone against `LANG` and `TZ`; a live agent has not been re-measured yet.
  The locale comes from `LC_ALL`, else `LANG`, without its charset or modifier (`en_AU.UTF-8`
  becomes `en-AU`; `C` and `POSIX` count as unset). The time zone comes from `TZ` (a leading `:`
  is dropped). `TZ` is the real source: the fallback, `/etc/timezone`, is not shipped by Debian 13's
  tzdata, so it is used only if an image adds it. Before the pair is passed, node checks it the way
  camofox-browser does (`Intl.getCanonicalLocales`, an `Intl.DateTimeFormat` time zone), because a
  value it rejects, such as `LANG=UTF-8` or `TZ=AEST-10`, would stop camofox-browser starting. A
  rejected pair (logged in one line) or an incomplete one is not passed at all, and the browser
  keeps its own default. Set `CAMOFOX_LOCALE` and `CAMOFOX_TIMEZONE` to choose the pair
  explicitly (they are not checked); set both, because camofox-browser refuses to start with only
  one. Keep the time zone consistent with where the agent's traffic exits.
- Typing through `browser_type` fills fields at once; only cursor movement is humanised (a click
  moves the pointer along a curved path for about half a second).
- An interactive Cloudflare Turnstile widget waits at "Verify you are human". The agent clicks it
  itself (see the system-prompt rule above); only a challenge still uncleared after up to 2 tries goes to
  the human. A plain Cloudflare challenge page passed on its own in testing.
- File chooser and downloads: a human can use the file picker in the window; the agent's tools
  have no upload or download tool (the server has the routes).
