# Text AI: switch to the backup when a provider stalls

## Summary

On 2026-12-29 SLAI stalled and a 10-song batch sat at 0 songs for about 30
minutes with all four draft workers held, although DeepSeek and OpenAI were set
as backups. Two bugs kept the backups from being used:

- A `data: null` event crashed the stream reader with `'NoneType' object has no
  attribute 'get'`. That is not a provider error, so the chain stopped there.
- httpx limits the gap between bytes, not the whole reply. A stalled stream that
  keeps sending keep-alives never timed out.

## Product impact

- A stalled text AI is given up after its time limit (3 minutes for SLAI) and
  the next provider writes the text instead.
- For 5 minutes after a timeout that provider is tried last, so the rest of a
  batch does not wait for it again.

## Technical impact

- `LlmClient.chat_completion` applies `timeout_seconds` to the whole request.
- `_aggregate_streaming_chat_response` skips events that are not chunks, and
  raises a retryable `ExternalServiceError` when a stream ends without text.
- `TextProviderGateway` moves a timed-out provider, including its other models,
  behind the rest of the chain. It stays available as the last resort. Other
  failures still try the sibling model first, as before.
- A provider with no usable keys no longer ends the chain.
- The cooldown is kept in memory per process, so each worker learns it once.

## Migration/deploy

No migration. Deploy `platform_api` and restart its workers.
