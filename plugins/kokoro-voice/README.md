# kokoro-voice

Local Kokoro speech for Hermes: a TTS provider (`kokoro`) and a transcription provider
(`kokoro_sidecar`) that talk to a Kokoro sidecar named by `HERMES_KOKORO_SIDECAR_URL` and
`HERMES_KOKORO_SIDECAR_TOKEN`. See `docs/sidecars.md` for the sidecars.

The plugin is written on Hermes' public plugin SDK (`hermes_sdk`, Hermes 1.1.0 or newer). Four things
have no SDK equivalent yet, so the plugin still reads them from Hermes directly:

| Needed for | Hermes import | SDK gap |
| --- | --- | --- |
| Skip voice-mode and live-voice turns | `gateway.session_surface` (private) | `ctx.session` does not say that a turn is spoken |
| Same spoken wording as `text_to_speech` | `speech.synthesis.text_normalize` (private) | no spoken-text clean-up |
| `plugins.config.kokoro-voice` settings | `hermes_cli.config` (supported) | `ctx.services.settings` reads `plugins.entries` only |
| The audio folder where Hermes deletes files older than a day | `hermes_constants` (supported) | `ctx.services.media_dir` is a different folder that is never cleaned up; `media.save_inbound` is for received files |

## Reply audio (opt-in)

The Hermes mobile app shows a reply's audio player when the reply ends with a `MEDIA:<path>` line,
but Hermes never speaks `voice.auto_tts` for an app chat. This setting makes the plugin append that
clip to typed app replies. The line is a bare `MEDIA:<path>`: the `[[audio_as_voice]]` marker only
tells messaging adapters (Telegram) to send a voice note, and Desktop would show it as literal text.

```yaml
plugins:
  enabled:
    - kokoro-voice
  config:
    kokoro-voice:
      reply_audio:
        enabled: true      # default off
        max_seconds: 60    # 5-120; the clip covers about the first 60 s (~150 words) of the reply
        clients: [mobile, unknown]   # default; kinds: mobile, desktop, webapp, tui, unknown
```

How it works:

- A `transform_llm_output` hook, registered **without** `hold_stream`. The text streams as usual;
  the rewrite is a pure append, so a client that already showed the text only receives the audio
  tag after it.
- The spoken text is Hermes' own `prepare_spoken_text` of the final reply (markdown, code and
  identifiers stripped), cut at a sentence boundary near `max_seconds`. The model is not asked to
  write differently for the ear.
- The clip is Ogg/Opus from the sidecar, written to the profile's audio cache next to
  `text_to_speech` output.

It adds audio only when all of these hold; otherwise the reply is returned unchanged:

- `reply_audio.enabled` is `true`;
- the turn is an app chat (the agent's platform is `desktop`, which the mobile app and Desktop share). Telegram,
  Slack, Discord, A2A, cron, Kanban, sub-agents and the CLI/TUI are never touched;
- the client that submitted the turn is in `reply_audio.clients`. The kind is the label the client
  declares on connect (the SDK's `session.turn_client.kind`; `unknown` when it declared none). Hermes Desktop
  declares `desktop` (`webapp` behind the browser bridge) and already has its own Read aloud, so it
  is skipped by default; the mobile app and any client that declares no kind get the clip. The label
  is self-declared, only decides whether a clip is useful, and grants nothing. A turn submitted
  before the client's first handshake lands carries no label and gets the clip;
- a person submitted the turn: Kanban wakes, background-process notices and delegation results (core's
  `session.turn_origin` is set) never get a clip, and a turn core cannot classify is left as it is;
- the reply is not a silence marker (`[SILENT]`, `NO_REPLY`, or a reply closed by one), judged by core's own
  detector, because a clip appended after the marker would stop core hiding it;
- the turn is not a voice-mode or live-voice turn (the app already speaks those);
- the reply is non-empty and has no audio `MEDIA:` tag or `[[audio_as_voice]]` of its own (a reply that
  already carries either is left as it is);
- the sidecar answers with Ogg audio within 20 seconds.

A missing sidecar setting, a refused or failed synthesis and a timeout all leave the text reply
as it was; the hook never withholds it or waits longer than the 20-second bound.
