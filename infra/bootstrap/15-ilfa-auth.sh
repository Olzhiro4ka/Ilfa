#!/bin/sh
case "${ILFA_AUTH_MODE:-}" in
  local)
    ILFA_AUTH_LOCATION='return 204;'
    ILFA_ROLE_DIRECTIVE='proxy_set_header X-Ilfa-Role operator; proxy_set_header X-Ilfa-User local-operator;'
    ;;
  external)
    : "${ILFA_AUTH_HOST:?external authentication host required}"
    case "$ILFA_AUTH_HOST" in *[!a-zA-Z0-9.-]*) exit 64 ;; esac
    # These literals are Nginx directives with Nginx variables.
    # shellcheck disable=SC2016,SC2089
    ILFA_AUTH_LOCATION='proxy_pass https://'"$ILFA_AUTH_HOST"'/verify;
      proxy_ssl_server_name on;
      proxy_ssl_verify on;
      proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
      proxy_pass_request_body off;
      proxy_set_header Content-Length "";
      proxy_set_header Authorization "";
      proxy_set_header X-Ilfa-Role "";
      proxy_set_header X-Ilfa-User "";
      proxy_set_header X-Original-URI $request_uri;
      proxy_set_header X-Original-Method $request_method;'
    # shellcheck disable=SC2016
    ILFA_ROLE_DIRECTIVE='auth_request_set $staff_role $upstream_http_x_ilfa_role;
      auth_request_set $staff_user $upstream_http_x_ilfa_user;
      proxy_set_header X-Ilfa-Role $staff_role;
      proxy_set_header X-Ilfa-User $staff_user;'
    ;;
  *) echo "Set ILFA_AUTH_MODE" >&2; exit 64 ;;
esac
# Reject values unsafe to interpolate into nginx configuration.
case "${ILFA_PROXY_TOKEN:-}" in ''|*[!a-zA-Z0-9_-]*) exit 64 ;; esac
[ "${#ILFA_PROXY_TOKEN}" -ge 32 ] || exit 64
# Nginx's entrypoint substitutes these values into the configuration template.
# shellcheck disable=SC2090
export ILFA_AUTH_LOCATION ILFA_ROLE_DIRECTIVE
ILFA_DNS=$(awk '/^nameserver[[:space:]]/ { print $2; exit }' /etc/resolv.conf)
: "${ILFA_DNS:?resolver required}"
: "${ILFA_API_UPSTREAM:=api}"
case "$ILFA_API_UPSTREAM" in *[!a-zA-Z0-9.-]*) exit 64 ;; esac
export ILFA_DNS ILFA_API_UPSTREAM
