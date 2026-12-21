# kokoro-voice

Local Kokoro speech for Hermes: a TTS provider (`kokoro`) and a transcription provider
(`kokoro_sidecar`) that talk to a Kokoro sidecar named by `HERMES_KOKORO_SIDECAR_URL` and
`HERMES_KOKORO_SIDECAR_TOKEN`. See `docs/sidecars.md` for the sidecars.

## Reply audio (opt-in)

The Hermes mobile app and Desktop show a reply's audio player when the reply ends with
`[[audio_as_voice]]` and a `MEDIA:<path>` line, but Hermes never speaks `voice.auto_tts` for an
app chat. This setting makes the plugin append that clip to every typed app reply.

```yaml
plugins:
  enabled:
    - kokoro-voice
  config:
    kokoro-voice:
      reply_audio:
        enabled: true      # default off
        max_seconds: 60    # 5-120; the clip covers about the first 60 s (~150 words) of the reply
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
- the turn is an app chat (the agent's platform is `desktop`: the mobile app and Desktop). Telegram,
  Slack, Discord, A2A, cron, Kanban, sub-agents and the CLI/TUI are never touched;
- the turn is not a voice-mode or live-voice turn (the app already speaks those);
- the reply is non-empty and has no audio `MEDIA:` tag or `[[audio_as_voice]]` of its own;
- the sidecar answers with Ogg audio within 20 seconds.

A missing sidecar setting, a refused or failed synthesis and a timeout all leave the text reply
as it was; the hook never withholds it or waits longer than the 20-second bound.
