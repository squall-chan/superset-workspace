"""Smoke-test config for the Workspaces extension (docker-compose)."""

from flask_appbuilder.security.manager import AUTH_LDAP

EXTENSIONS_PATH = "/app/extensions"
PREVENT_UNSAFE_DB_CONNECTIONS = False

# --- LDAP auth (live go-ldap-admin-openldap on the host) --------------------
AUTH_TYPE = AUTH_LDAP
AUTH_LDAP_SERVER = "ldap://ldap.example.com:389"
AUTH_LDAP_USERNAME_FORMAT = "uid=%s,ou=people,dc=example,dc=com"
AUTH_LDAP_SEARCH = "ou=people,dc=example,dc=com"
AUTH_LDAP_UID_FIELD = "uid"
AUTH_LDAP_BIND_USER = "cn=admin,dc=example,dc=com"
AUTH_LDAP_BIND_PASSWORD = "change-me-ldap-password"
AUTH_USER_REGISTRATION = True
# FAB role-sync-at-login REPLACES the user's whole role set from
# AUTH_ROLES_MAPPING — it would wipe the extension's derived [WS:*] roles on
# every login. The extension's own login hook (sync_user_on_login) handles
# workspace-role reconciliation; keep this off.
AUTH_ROLES_SYNC_AT_LOGIN = False
# NOTE: with AUTH_ROLES_SYNC_AT_LOGIN=False, AUTH_ROLES_MAPPING is NOT applied
# at login. Host admin promotion is a MANUAL FAB role grant (the LDAP
# cn=superset-admins group is informational only in this setup).
AUTH_ROLES_MAPPING = {
    "cn=superset-admins,ou=groups,dc=example,dc=com": ["Admin"],
}
# admin (LDAP) got the Admin role via a manual grant at bootstrap; everyone
# else lands on Gamma.
# Gamma is the host base role the workspace extension assumes: the extension's
# read/write scoping confines Gamma's broad perms to the active workspace, and
# derived [WS:*] roles add the workspace capabilities on top. A Public-only
# base role would 403 every host read (no can_read anywhere).
AUTH_USER_REGISTRATION_ROLE = "Gamma"
# Superset 6.1.0 views/base.py reads this key when AUTH_USER_REGISTRATION is
# on, but the key was removed from the image's config — define it (empty =
# recaptcha disabled).
RECAPTCHA_PUBLIC_KEY = ""
