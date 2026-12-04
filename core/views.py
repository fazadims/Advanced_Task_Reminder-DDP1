import os

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.shortcuts import redirect, render
from django.urls import reverse
from googleapiclient.errors import HttpError

from core.services.gcal_sync import (
    build_google_oauth_flow,
    connect_demo_gcal,
    get_user_preference,
    is_gcal_oauth_configured,
    sync_two_way_gcal,
)


class IndonesianUserCreationForm(UserCreationForm):
    """UserCreationForm with Bahasa Indonesia labels and validation messages."""

    error_messages = {
        "password_mismatch": "Konfirmasi kata sandi tidak cocok.",
    }

    class Meta(UserCreationForm.Meta):
        error_messages = {
            "username": {
                "unique": "Nama pengguna ini sudah digunakan.",
            },
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Nama Pengguna"
        self.fields["username"].error_messages.update(
            {
                "required": "Nama pengguna wajib diisi.",
                "unique": "Nama pengguna ini sudah digunakan.",
                "invalid": "Nama pengguna hanya boleh berisi huruf, angka, dan karakter @/./+/-/_.",
            }
        )
        self.fields["password1"].label = "Kata Sandi"
        self.fields["password1"].error_messages.update(
            {
                "required": "Kata sandi wajib diisi.",
            }
        )
        self.fields["password2"].label = "Konfirmasi Kata Sandi"
        self.fields["password2"].error_messages.update(
            {
                "required": "Konfirmasi kata sandi wajib diisi.",
            }
        )

    def _post_clean(self):
        super()._post_clean()
        password_errors = self._errors.get("password2")
        if not password_errors:
            return
        code_map = {
            "password_too_short": "Kata sandi terlalu pendek. Minimal harus 8 karakter.",
            "password_too_similar": "Kata sandi terlalu mirip dengan nama pengguna atau data akunmu.",
            "password_too_common": "Kata sandi ini terlalu umum dipakai. Pilih kombinasi yang lebih unik.",
            "password_entirely_numeric": "Kata sandi tidak boleh hanya terdiri dari angka.",
        }
        translated = []
        for err in password_errors.as_data():
            if err.code in code_map:
                err.message = code_map[err.code]
            translated.append(err)
        self._errors["password2"] = self.error_class(translated)


def register_view(request):
    """User registration view in Bahasa Indonesia."""
    if request.user.is_authenticated:
        return redirect("tasks:task_list")
    if request.method == "POST":
        form = IndonesianUserCreationForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            return redirect("tasks:task_list")
    else:
        form = IndonesianUserCreationForm()
    return render(request, "registration/register.html", {"form": form})


def _resolve_gcal_redirect_uri(request) -> str:
    """Memakai GOOGLE_REDIRECT_URI jika diatur eksplisit di .env, selain itu mengikuti host request."""
    explicit_env = os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
    if explicit_env:
        return explicit_env
    return request.build_absolute_uri(reverse("core:gcal_callback"))


@login_required
def gcal_connect(request):
    force_demo = request.GET.get("mode") == "demo"
    if force_demo or not is_gcal_oauth_configured():
        connect_demo_gcal(request.user)
        if not is_gcal_oauth_configured():
            messages.success(
                request,
                "Google Calendar terhubung dalam Mode Demo (GOOGLE_CLIENT_ID & GOOGLE_CLIENT_SECRET belum diisi di .env). "
                "Klik 'Sync GCal Sekarang' untuk simulasi dua arah, atau atur OAuth asli lewat panduan di bawah.",
            )
        else:
            messages.success(
                request,
                "Google Calendar terhubung dalam Mode Demo. Klik 'Sync GCal Sekarang' untuk mencoba simulasi sinkronisasi.",
            )
        return redirect("brp:dashboard")

    redirect_uri = _resolve_gcal_redirect_uri(request)
    flow = build_google_oauth_flow(redirect_uri=redirect_uri)
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    request.session["gcal_oauth_state"] = state
    request.session["gcal_oauth_redirect_uri"] = redirect_uri
    code_verifier = getattr(flow, "code_verifier", None)
    if code_verifier:
        request.session["gcal_oauth_code_verifier"] = code_verifier
    return redirect(auth_url)


@login_required
def gcal_callback(request):
    if request.GET.get("error"):
        messages.error(request, "Otorisasi Google Calendar dibatalkan oleh pengguna.")
        return redirect("brp:dashboard")

    saved_state = request.session.pop("gcal_oauth_state", None)
    incoming_state = request.GET.get("state")
    if not saved_state or saved_state != incoming_state:
        messages.error(request, "State OAuth Google Calendar tidak valid. Silakan coba hubungkan ulang.")
        return redirect("brp:dashboard")

    code = request.GET.get("code")
    if not code:
        messages.error(request, "Otorisasi Google Calendar dibatalkan.")
        return redirect("brp:dashboard")

    redirect_uri = request.session.pop("gcal_oauth_redirect_uri", None) or _resolve_gcal_redirect_uri(request)
    code_verifier = request.session.pop("gcal_oauth_code_verifier", None)

    try:
        flow = build_google_oauth_flow(
            state=saved_state,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
        )
        flow.fetch_token(code=code)
    except Exception as exc:
        messages.error(request, f"Gagal menyelesaikan otorisasi Google Calendar: {exc}")
        return redirect("brp:dashboard")

    pref = get_user_preference(request.user)
    pref.gcal_credentials_json = flow.credentials.to_json()
    pref.gcal_sync_token = ""
    pref.save(update_fields=["gcal_credentials_json", "gcal_sync_token"])

    messages.success(request, "Google Calendar berhasil terhubung!")
    return redirect("brp:dashboard")


@login_required
def gcal_sync_now(request):
    if request.method == "POST":
        try:
            res = sync_two_way_gcal(request.user)
            mode_label = " [Mode Demo]" if res.get("mode") == "demo" else ""
            messages.success(
                request,
                f"Sinkronisasi Google Calendar{mode_label} selesai "
                f"({res['pushed']} tugas dikirim, {res['pulled']} event ditarik & dipetakan ke BRP).",
            )
        except (ValueError, HttpError) as exc:
            messages.error(request, f"Gagal sinkronisasi Google Calendar: {exc}")
    return redirect("brp:dashboard")


@login_required
def gcal_disconnect(request):
    if request.method == "POST":
        pref = get_user_preference(request.user)
        pref.gcal_credentials_json = ""
        pref.gcal_sync_token = ""
        pref.save(update_fields=["gcal_credentials_json", "gcal_sync_token"])
        messages.info(request, "Koneksi Google Calendar telah diputuskan.")
    return redirect("brp:dashboard")
