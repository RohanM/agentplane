# shellcheck shell=bash
# agentctl library, sourced by bin/agentctl (never run directly). GitHub through the gateway (ADR 0032 step 4,
# docs/plans/github-stand-in-tokens.md): the gateway's TLS certificate, what an agent with a git grant gets,
# and github-token, which gives the gateway a new installation token of the operator's GitHub App.

# ---------------------------------------------------------------- the gateway's certificate
# The GitHub listener (:4200) speaks TLS, since gh speaks only HTTPS to a GitHub Enterprise host. Its leaf
# certificate is for `gateway`, the name agents reach it by, from a CA made with it whose key is never stored:
# nothing can sign another certificate with it. The CA is also name-constrained to DNS:gateway, so even a
# copy of its key taken while it existed can't sign for any other host. Agents with a git grant trust it.
#   $GW_TLS/gateway.key, gateway.crt   the leaf: the gateway reads them at /data/tls (agentplane only, 0600 key)
#   $GW_TLS/ca/gateway-ca.pem          the CA certificate, and its OpenSSL hash link: mounted into those agents
# Made once, on the first gateway config apply (up gateway); kept while the leaf verifies against the CA. To
# replace them: remove $GW_TLS, agentctl up gateway, then recreate each agent with a git grant.
GW_TLS=$GW_DIR/tls
GW_CA=$GW_TLS/ca
TLS_DAYS=3650

gateway_tls_ok() {
  [[ -s "$GW_TLS/gateway.key" && -s "$GW_CA/gateway-ca.pem" ]] \
    && openssl verify -CAfile "$GW_CA/gateway-ca.pem" "$GW_TLS/gateway.crt" >/dev/null 2>&1
}

ensure_gateway_tls() {
  gateway_tls_ok && return 0
  local new=$GW_TLS.new cakey hash
  rm -rf "$new"
  install -d -m 0700 "$new"
  install -d -m 0755 "$new/ca"
  # The CA's key lives in this shell's memory only, and reaches openssl through pipes.
  cakey=$(openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256) || die "openssl failed to make a key"
  openssl req -x509 -new -key <(printf '%s\n' "$cakey") -out "$new/ca/gateway-ca.pem" -days "$TLS_DAYS" \
    -subj "/CN=agentplane gateway CA" -addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
    -addext "keyUsage=critical,keyCertSign" -addext "nameConstraints=critical,permitted;DNS:gateway" \
    2>/dev/null || die "openssl failed to make the gateway's CA"
  (umask 077; openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out "$new/gateway.key") \
    || die "openssl failed to make a key"
  openssl req -new -key "$new/gateway.key" -subj /CN=gateway 2>/dev/null \
    | openssl x509 -req -CA "$new/ca/gateway-ca.pem" -CAkey <(printf '%s\n' "$cakey") -days "$TLS_DAYS" \
        -set_serial "0x$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')" -out "$new/gateway.crt" \
        -extfile <(printf '%s\n' "basicConstraints=critical,CA:FALSE" "keyUsage=critical,digitalSignature" \
                     "extendedKeyUsage=serverAuth" "subjectAltName=DNS:gateway") 2>/dev/null \
    || die "openssl failed to sign the gateway's certificate"
  cakey=""
  chmod 0644 "$new/gateway.crt" "$new/ca/gateway-ca.pem"
  hash=$(openssl x509 -hash -noout -in "$new/ca/gateway-ca.pem") || die "openssl can't read the new CA"
  ln -s gateway-ca.pem "$new/ca/$hash.0"   # what OpenSSL looks up in SSL_CERT_DIR
  rm -rf "$GW_TLS"
  mv "$new" "$GW_TLS"
  say "made the gateway's TLS certificate for its GitHub listener ($GW_TLS; CA name-constrained to gateway)"
}

# ---------------------------------------------------------------- agents with a git grant
# What pi_docker gives an agent whose profile grants git (P[git]): gh and git use the gateway as GitHub, with
# the agent's gateway token as the stand-in credential, and trust the gateway's CA. Agents without get none of
# it. git's settings come as environment config (git >= 2.31; command scope), not a file: the URL rewrite, the
# CA, and an extraHeader with the stand-in, sent with the first request. (A credential helper doesn't work: the
# gateway's 401 names no scheme, so git never sends what a helper returns; checked with git 2.43.) gh reads
# GH_HOST and GH_ENTERPRISE_TOKEN, sends REST to /api/v3/, and finds the CA through SSL_CERT_DIR (Go, as
# OpenSSL and so curl and Python do); Node through NODE_EXTRA_CA_CERTS.
# The two values holding the token pass by name from pi_docker's environment, never as arguments.
AGENT_CA_DIR=/etc/agentplane/gateway-ca   # made in images/pi/Dockerfile
GITHUB_HOST=gateway:4200
GITHUB_AGENT_FLAGS=(
  -v "$GW_CA:$AGENT_CA_DIR:ro"
  -e "SSL_CERT_DIR=$AGENT_CA_DIR:/etc/ssl/certs" -e "NODE_EXTRA_CA_CERTS=$AGENT_CA_DIR/gateway-ca.pem"
  -e "GH_HOST=$GITHUB_HOST" -e GH_ENTERPRISE_TOKEN
  -e GIT_CONFIG_COUNT=3
  -e "GIT_CONFIG_KEY_0=url.https://$GITHUB_HOST/.insteadOf" -e "GIT_CONFIG_VALUE_0=https://github.com/"
  -e "GIT_CONFIG_KEY_1=http.https://$GITHUB_HOST/.sslCAInfo" -e "GIT_CONFIG_VALUE_1=$AGENT_CA_DIR/gateway-ca.pem"
  -e "GIT_CONFIG_KEY_2=http.https://$GITHUB_HOST/.extraHeader" -e GIT_CONFIG_VALUE_2
)

# github_grants_mapped PROFILE: spawn and recreate refuse a profile (loaded in P) whose git grant names a repo the
# site's GITHUB_REPOS doesn't map. Needs load_site. The gateway render only warns about one, so that it can't
# block another agent's revocation.
github_grants_mapped() {
  [[ -z "${P[git]}" ]] || render github-grants "$AP_OPT/profiles/$1.yaml" "${GITHUB_REPOS:-}" || exit 1
}

# github_agent_env TOKEN-FILE: set GH_ENTERPRISE_TOKEN and GIT_CONFIG_VALUE_2 from the agent's token; the
# caller declares them local -x.
github_agent_env() {
  [[ -s "$GW_CA/gateway-ca.pem" ]] \
    || die "the gateway has no TLS certificate yet, which agents with a git grant need: agentctl up gateway"
  GH_ENTERPRISE_TOKEN=$(<"$1")
  GIT_CONFIG_VALUE_2="Authorization: Basic $(printf 'x-access-token:%s' "$GH_ENTERPRISE_TOKEN" | base64 -w0)"
}

# ---------------------------------------------------------------- github-token
# A GitHub App installation token lasts an hour. agentctl github-token mints one and gives it to the gateway;
# agentplane-github-token.timer runs it every 30 minutes, and up gateway after starting a gateway (a new
# container starts with none). Site config: GITHUB_APP_ID, GITHUB_INSTALLATION_ID, GITHUB_REPOS.
#   1. a JWT signed with the App's key (secrets/github/app.pem, read here only: never mounted anywhere);
#   2. POST /app/installations/<id>/access_tokens, for the mapped repos and the App's permissions only
#      (render.py github-request); the JWT goes to curl on stdin;
#   3. GitHub's answer -> the token and git's Basic value (render.py github-creds) -> the gateway, on the
#      stdin of a fixed command run inside its container (GITHUB_TOKEN_SH), into its tmpfs.
# The token passes through pipes only: never a command line or the host's disk. On failure the operator is
# notified (when the gateway can still send it); git and gh through the gateway then fail within the hour.
GITHUB_APP_KEY=$SECRETS/github/app.pem
GITHUB_API=https://api.github.com
# shellcheck disable=SC2016  # expanded by the container's sh, not here
GITHUB_TOKEN_SH='umask 077 && IFS= read -r t && IFS= read -r b && [ -n "$t" ] && [ -n "$b" ] && mkdir -p /tmp/github && printf %s "$t" >/tmp/github/api_token.new && printf %s "$b" >/tmp/github/git_basic.new && mv -f /tmp/github/api_token.new /tmp/github/api_token && mv -f /tmp/github/git_basic.new /tmp/github/git_basic'

b64url() { base64 -w0 | tr '+/' '-_' | tr -d '='; }

# github_mint: steps 1-3. A subshell, so a die stops only it.
github_mint() (
  load_site
  [[ "${GITHUB_APP_ID:-}" =~ ^[1-9][0-9]{0,15}$ ]] || die "GITHUB_APP_ID in $AP_ETC/site.env must be the App's id (see site.example/site.env)"
  [[ "${GITHUB_INSTALLATION_ID:-}" =~ ^[1-9][0-9]{0,15}$ ]] \
    || die "GITHUB_INSTALLATION_ID in $AP_ETC/site.env must be the App installation's id (see site.example/site.env)"
  [[ -r "$GITHUB_APP_KEY" ]] || die "can't read the GitHub App's key $GITHUB_APP_KEY (see site.example/secrets.README)"
  gateway_running || die "the gateway isn't running (agentctl up gateway)"
  local body now jwt
  body=$(render github-request "${GITHUB_REPOS:-}") || exit 1
  now=$(date +%s)
  # GitHub's rules: RS256, issued at most 60s ago (clocks drift), expiring within 10 minutes.
  jwt=$(printf '%s' '{"alg":"RS256","typ":"JWT"}' | b64url).$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' \
        "$((now - 60))" "$((now + 540))" "$GITHUB_APP_ID" | b64url)
  jwt+=.$(printf '%s' "$jwt" | openssl dgst -sha256 -sign "$GITHUB_APP_KEY" -binary | b64url) \
    || die "openssl couldn't sign with $GITHUB_APP_KEY (a PEM private key, from the App's settings)"
  printf 'header = "Authorization: Bearer %s"\n' "$jwt" \
    | curl -sS --fail-with-body -m 30 --proto '=https' --config - -X POST \
        -H "Accept: application/vnd.github+json" -H "X-GitHub-Api-Version: 2022-11-28" \
        --data-binary "$body" "$GITHUB_API/app/installations/$GITHUB_INSTALLATION_ID/access_tokens" \
    | render github-creds \
    | timeout 30 docker exec -i ap-gateway sh -c "$GITHUB_TOKEN_SH" \
    || die "no new GitHub token for the gateway (above)"
)

cmd_github_token() {
  [[ $# -eq 0 ]] || die "usage: agentctl github-token"
  if killed; then
    say "the kill switch is set: no GitHub token minted (the gateway is down; agentctl resume mints one)"
    return 0
  fi
  if github_mint; then
    say "the gateway has a new GitHub token (valid for an hour)"
    return 0
  fi
  tmp_dir   # here, so the notify subshell's temporary files are removed when agentctl exits
  printf '%s\n' "agentplane: agentctl github-token failed: the gateway has no new GitHub token, so git and gh" \
    "through it stop working within the hour. journalctl -u agentplane-github-token" \
    | (cmd_notify) >/dev/null 2>&1 || true
  die "github-token failed; the operator is notified on Telegram if the gateway could send it"
}
