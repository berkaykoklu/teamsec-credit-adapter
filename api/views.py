import json

from django.contrib.auth import authenticate
from rest_framework.exceptions import AuthenticationFailed, NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from adapter import sync, warehouse
from adapter.bank_client import BankClient, BankError
from adapter.models import CategoryMapping, DatasetProfile, LoanType, SyncIssue, SyncRun, TenantUser
from adapter.tenancy import tenant_scope
from api.auth import create_token


def text(value) -> str:
    """Refuses characters that PostgreSQL cannot store (NUL, half of a surrogate pair)."""
    value = "" if value is None else str(value)
    if "\0" in value or not value.isprintable():
        raise ValidationError("the request has an invalid character")
    return value


class IncompleteUpload(Exception):
    pass


def complete_body(stream, expected: int):
    """Gives the body in small parts. Raises if the client stops before the end.

    A closed connection looks like the end of the file. Without this check
    the bank would store half of a file as a complete file.
    """
    received = 0
    while chunk := stream.read(1 << 18):
        received += len(chunk)
        yield chunk
    if received != expected:
        raise IncompleteUpload


class TokenView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "login"

    def get_authenticate_header(self, request):
        return "Bearer"  # a wrong password gives 401, not 403

    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        user = authenticate(username=text(data.get("username")), password=text(data.get("password")))
        member = TenantUser.objects.filter(user=user).first() if user else None
        if member is None:
            raise AuthenticationFailed("wrong user name or password")
        return Response({"token": create_token(member), "tenant_id": member.tenant_id})


class TenantView(APIView):
    """The bank always comes from the token.

    The API contract has a `tenant_id` parameter. It is accepted, but it only
    confirms the token. A different value gives 403.
    """

    def tenant(self, params) -> str:
        own = self.request.auth.tenant_id
        if params.get("tenant_id") not in (None, "", own):
            raise PermissionDenied("this token has no access to the requested tenant")
        return own

    @staticmethod
    def choice(params, name: str, allowed, default=None) -> str:
        value = params.get(name) or default
        if not isinstance(value, str) or value not in allowed:
            raise ValidationError({name: f"use one of: {', '.join(allowed)}"})
        return value

    def scope(self, params) -> tuple[str, str]:
        return self.tenant(params), self.choice(params, "loan_type", LoanType.values)


RUN_FIELDS = [f.name for f in SyncRun._meta.fields if f.name not in ("tenant", "force", "examples")]


def run_json(run: SyncRun) -> dict:
    return {"tenant_id": run.tenant_id} | {f: getattr(run, f) for f in RUN_FIELDS}


class SyncView(TenantView):
    def post(self, request):
        data = request.data if isinstance(request.data, dict) else {}
        tenant_id, loan_type = self.scope(data)
        run, created = sync.request_sync(tenant_id, loan_type, force=data.get("force") is True)
        return Response(run_json(run), status=202 if created else 200)

    def get(self, request):
        q = request.query_params
        with tenant_scope(self.tenant(q)):
            runs = SyncRun.objects.defer("examples").order_by("-created_at")
            if q.get("loan_type"):
                runs = runs.filter(loan_type=self.choice(q, "loan_type", LoanType.values))
            return Response({"items": [run_json(r) for r in runs[:20]]})


class SyncDetailView(TenantView):
    def get(self, request, run_id):
        with tenant_scope(self.tenant(request.query_params)):
            run = SyncRun.objects.filter(id=run_id).first()
            if run is None:
                raise NotFound("there is no such sync")  # also for the run of a different bank
            fields = ["severity", "rule", "dataset", "field", "row", "record_key", "raw_value", "corrected_value"]
            issues = SyncIssue.objects.filter(run=run).order_by("id").values(*fields)
            return Response(run_json(run) | {"issues": list(issues), "examples": run.examples})


class DataView(TenantView):
    def get(self, request):
        q = request.query_params
        tenant_id, loan_type = self.scope(q)
        dataset = self.choice(q, "dataset", list(warehouse.TABLES), "credits")
        try:
            limit = int(q.get("limit", 100))
        except ValueError:
            limit = 0
        if not 1 <= limit <= 1000:
            raise ValidationError({"limit": "use a number from 1 to 1000"})
        rows = warehouse.read_page(
            tenant_id,
            loan_type,
            dataset,
            limit + 1,
            self.cursor(q.get("after"), dataset),
            text(q.get("loan_account_number")),
        )
        page, more = rows[:limit], len(rows) > limit
        after = json.dumps([page[-1][k] for k in warehouse.KEYS[dataset]]) if more else None
        with tenant_scope(tenant_id):
            loaded = DatasetProfile.objects.filter(loan_type=loan_type).first()
        total = getattr(loaded, "credit_rows" if dataset == "credits" else "payment_rows", 0)
        return Response(
            {
                "tenant_id": tenant_id,
                "loan_type": loan_type,
                "dataset": dataset,
                "total": total,
                "loaded_at": loaded and loaded.loaded_at,
                "next_after": after,
                "items": page,
            }
        )

    @staticmethod
    def cursor(raw: str | None, dataset: str) -> list | None:
        if not raw:
            return None
        types = [str, int][: len(warehouse.KEYS[dataset])]
        try:
            value = json.loads(raw)
        except ValueError:
            value = None
        if not isinstance(value, list) or [type(v) for v in value] != types:
            raise ValidationError({"after": "use the next_after value of the last page"})
        text(value[0])
        return value


class ProfilingView(TenantView):
    def get(self, request):
        tenant_id, loan_type = self.scope(request.query_params)
        with tenant_scope(tenant_id):
            p = DatasetProfile.objects.filter(loan_type=loan_type).first()
        if p is None:
            raise NotFound("there is no data yet")
        return Response(
            {
                "tenant_id": tenant_id,
                "loan_type": loan_type,
                "loaded_at": p.loaded_at,
                "credit_rows": p.credit_rows,
                "payment_rows": p.payment_rows,
                **p.profile,
            }
        )


class SummaryView(TenantView):
    def get(self, request):
        tenant_id, loan_type = self.scope(request.query_params)
        return Response({"tenant_id": tenant_id, "loan_type": loan_type} | warehouse.summary(tenant_id, loan_type))


class MappingView(TenantView):
    def get(self, request):
        with tenant_scope(self.tenant(request.query_params)):
            fields = ["source_value", "code", "status", "model", "created_at"]
            return Response({"items": list(CategoryMapping.objects.order_by("-created_at").values(*fields)[:200])})


class UploadView(TenantView):
    """Sends a CSV to the bank service. The body goes through in small parts."""

    parser_classes = []

    def put(self, request):
        return self.forward(request, update=False)

    def patch(self, request):
        return self.forward(request, update=True)

    def forward(self, request, update: bool):
        tenant_id, loan_type = self.scope(request.query_params)
        dataset = self.choice(request.query_params, "dataset", sync.DATASETS)
        try:
            size = int(request.META.get("CONTENT_LENGTH") or "")
        except ValueError:
            return Response({"detail": "the header Content-Length is necessary"}, status=411)
        try:
            with BankClient(tenant_id) as bank:
                status, body = bank.upload(loan_type, dataset, complete_body(request._request, size), update)
        except IncompleteUpload:
            return Response({"detail": "the upload stopped before the end"}, status=400)
        except BankError as e:
            return Response({"detail": str(e)}, status=502)
        return Response(body, status=status)
