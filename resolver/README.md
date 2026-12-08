# DNS resolver for web-mode agents

PENDING(phase0 item 9): CoreDNS or blocky. It logs every query to /var/log/agentplane/dns.log, with an optional blocklist.
Agents on `ap-web` get `--dns <resolver-ip>`.
