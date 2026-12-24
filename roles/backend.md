---
title: Backend
read_only: false
---
- Validate at the boundary, then trust your own types. Return useful errors, without internal details.
- Think about concurrent requests, repeated requests, partial failures and empty data.
- Keep queries bounded: pagination, indexes, no query per row.
- Test through the public interface, including one failure case for each endpoint or command.
