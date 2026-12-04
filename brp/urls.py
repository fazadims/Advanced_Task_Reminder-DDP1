from django.urls import path
from . import views

app_name = "brp"

urlpatterns = [
    path("", views.brp_dashboard, name="dashboard"),
    path("course/add/", views.add_course, name="add_course"),
    path("course/<int:course_id>/delete/", views.delete_course, name="delete_course"),
    path("course/<int:course_id>/component/add/", views.add_component, name="add_component"),
    path("course/<int:course_id>/parse/", views.parse_brp_upload, name="parse_upload"),
    path("course/<int:course_id>/parse/confirm/", views.confirm_brp_parse, name="confirm_parse"),
    path("parse/cancel/", views.cancel_brp_parse, name="cancel_parse"),
    path("component/<int:comp_id>/edit/", views.edit_component, name="edit_component"),
    path("component/<int:comp_id>/delete/", views.delete_component, name="delete_component"),
    path("demo-seed/", views.load_demo_brp, name="load_demo"),
    path("export-json/", views.export_brp_json, name="export_json"),
    path("import-json/", views.import_brp_json, name="import_json"),
    path("preset/fasilkom-sem1/", views.load_builtin_preset, name="load_preset"),
    path("sync-scele/", views.sync_scele_ics, name="sync_scele"),
]