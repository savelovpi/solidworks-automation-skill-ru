# Verifying files produced during a SOLIDWORKS operation

Prefer a new output directory inside the project. Compare each requested deliverable with its state before the operation. Record the canonical path, existence, size and, where available, SHA-256 digest. Check allowed paths before reading files. Keep this comparison independent of the model's description of its own work.

| Evidence | Decision |
| --- | --- |
| The approved target was absent before the operation and now exists, or its content hash changed | Check the file format and engineering result. |
| Content hashes match | Report unchanged content, even if the timestamp changed. |
| Missing baseline, incomplete scan, unsupported format, unreadable file or path outside the checked scope | Mark the result unverified. |

An absent entry proves a new file only when the baseline covered the path and extension completely. Directory links cannot expand the approved scope. Treat scan errors as uncertainty. A byte-identical regeneration cannot be distinguished from reuse by hashing alone.

Check models, drawings, exports, previews and reports separately. A new preview does not establish that the referenced model was regenerated. Reopen native files where authorized, compare dimensions and inspect views as described in [review](review.md). If a tool provides no baseline, describe the evidence actually available.
