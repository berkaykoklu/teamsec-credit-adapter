"""The only way to reach tenant data: open a scope for one bank."""

from contextlib import contextmanager

from django.db import connection, transaction


class TenantScopeError(RuntimeError):
    pass


@contextmanager
def tenant_scope(tenant_id: str):
    """Runs a transaction in which PostgreSQL shows only the rows of `tenant_id`.

    The setting is local to the transaction. It cannot stay on the connection
    and reach the next request.
    """
    if not tenant_id:
        raise TenantScopeError("a tenant is necessary")
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SELECT current_setting('app.tenant_id', true)")
        current = cur.fetchone()[0]
        if current and current != tenant_id:
            raise TenantScopeError("a scope of a different tenant is open")
        cur.execute("SELECT set_config('app.tenant_id', %s, true)", [tenant_id])
        yield cur
