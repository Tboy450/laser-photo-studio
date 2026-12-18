# Preserve verified work zero after an interrupted perimeter trace

## Report

After USB drops or a perimeter check is otherwise interrupted, Studio no longer retains the work zero set before the trace. This report is about the job's alignment, not whether all edges of the perimeter were traced. The physical cause has not been established.

## Expected behavior

- Keep the last verified work zero and its coordinate context across a transport interruption or a cancelled trace. Mark the trace incomplete separately.
- Reconnect without automatically moving, homing, changing an offset, resuming the trace, or starting an engraving.
- Retain the original zero as usable only after fresh controller evidence verifies the same reference. If a controller reset, changed offset/reference, untrusted position, or insufficient evidence makes it ambiguous, show that zero is unverified and require operator verification or re-zeroing. Do not infer work zero from the head's last position.
- A successful retry should be a fresh trace relative to the verified original zero. A cancelled or incomplete trace must not be marked as passed.

## Offline acceptance cases

| Interruption | Expected result |
| --- | --- |
| USB drops mid-edge and reconnects with the original reference intact | Retain verified zero; trace remains incomplete and retry is manual. |
| User cancels partway through a trace | Keep zero if still verified; show cancelled, not passed. |
| Disconnect followed by reset, changed reference, or stale/missing status | Keep previous zero as a record only; block trace and engraving until verified. |
| Reconnect while controller is moving, or without trustworthy status | No motion, beam output, offset writes, or automatic retry; stay unverified. |

Use a simulated controller and assert both displayed state and outgoing commands. Run the same cases for Image, Sticker, Stock, and Total Travel modes where they share the recovery path. No live machine run is part of this PR note.

Related: #27 (closing-edge completion), #16 (broader recovery work).

Signed by: gpt dot
