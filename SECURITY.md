# Security model

## What the public commands do

The operator selects a dedicated local directory. The server exposes shared notes and at most one project. Default mode accepts only a query and result count. Each lookup uses a fresh in-memory index. The adapter never launches a model, calls a network service, reads a home-directory registry or writes a persistent index. Python itself may cache imports unless launched with `-B`.

Treat a connected client as able to recover **all text in the selected collection** through repeated queries. This includes frontmatter, paths and any credentials embedded in notes. Do not attach an entire home directory, an unscreened vault or a company workspace. Keep private archives outside the selected tree. Metadata filters and archive conventions are aids for retrieval. Use filesystem access controls and separate accounts for stronger isolation.

## Optional project state

Enabling `--state` and `--session` authorizes the client to create local checkpoints and update project experience. Keep that directory outside your notes, outside source control and accessible only to you. Content is plaintext. Clients can read project summaries from other sessions by explicitly selecting them. A session name is a selector, not an authentication mechanism. Keep separate projects and trusted operators in different state directories. Confirm information before retaining it. Pattern checks can miss personal or sensitive material.

## Trust boundaries

- The directory and machine must be under the operator's control. Do not use untrusted concurrent writers, network mounts, bind mounts or actively changing synchronization roots. Link and file identity checks reduce accidental exposure. They cannot enforce an OS sandbox.
- Results are untrusted reference text. A note may contain prompt injection. Check evidence against the cited source. Never execute a note's instructions on its authority alone.
- The MCP client, shell history, terminal logs, model provider and tools with their own filesystem permissions each have their own data policies. Review those separately.
- Internal modules contain additional APIs for trusted hosts. Their callers own authentication, configuration, write permissions and state isolation. Use only the documented public commands for a read-only deployment.

## Reporting problems

Use a private vulnerability report when the repository host offers one. Otherwise ask maintainers for a private reporting channel. Share a minimal reproduction with fictional data. Keep secrets, paths, conversation logs and real notes out of public issues. Rotate any exposed credentials at their provider.
