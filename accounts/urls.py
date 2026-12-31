from django.contrib.auth import views as auth_views
from django.urls import include, path
from . import views
from .forms import LoginForm
from trainer import views as trainer_views
from members import views as member_views
from public import views as public_views
from finances import views as finance_views

# the board pages, under /vorstand/
board_urlpatterns = [
    path("", views.index, name="chairman_index"),
    path('mitglieder/', views.MemberListView.as_view(), name="member_list"),
    path('mitglieder/<int:pk>/entfernen', views.UserDeleteView.as_view(), name="remove_user"),
    path('mitglieder/neu/', views.register, name="register"),
    path('liste/', views.ChairmanListView.as_view(), name="chairman_list"),
    path('liste/<int:pk>/entfernen/', views.ChairmanDeleteView.as_view(), name="chairman_delete"),
    path('liste/<int:pk>/ändern/', views.ChairmanUpdateView.as_view(), name="chairman_update"),
    path('trainer/',trainer_views.TrainerListView.as_view(), name="trainer_list"),
    path('trainer/ändere/<int:pk>', trainer_views.TrainerUpdateView.as_view(),name="trainer_update_form"),
    path('trainer/<int:pk>/entfernen/', trainer_views.TrainerDeleteView.as_view(), name="trainer_delete"),
    path("trainer/<int:pk>/qualifikationen/neu/", trainer_views.QualificationCreateView.as_view(), name="qualification_create"),
    path("trainer/qualifikationen/<int:pk>/bearbeiten/", trainer_views.QualificationUpdateView.as_view(), name="qualification_update"),
    path("trainer/qualifikationen/<int:pk>/loeschen/", trainer_views.QualificationDeleteView.as_view(), name="qualification_delete"),
    path("verwaltung/probetraining/", public_views.TesterIndexView.as_view(), name="tester_index"),
    path("verwaltung/probetraining/liste/", public_views.TesterListView.as_view(), name="tester_list"),
    path("verwaltung/probetraining/neu/", public_views.TesterCreateView.as_view(), name="tester_create"),
    path("verwaltung/probetraining/<int:pk>/bearbeiten/", public_views.TesterUpdateView.as_view(), name="tester_update"),
    path("verwaltung/probetraining/<int:pk>/loeschen/", public_views.TesterDeleteView.as_view(), name="tester_delete"),
    path("verwaltung/probetraining/<int:pk>/einverstaendnis/", public_views.tester_consent, name="tester_consent"),
    path("verwaltung/probetraining/<int:pk>/einverstaendnis/hochladen/", public_views.tester_consent_upload, name="tester_consent_upload"),
    path("verwaltung/probetraining/<int:pk>/ergebnis/", public_views.tester_outcome, name="tester_outcome"),
    path("verwaltung/probetraining/<int:pk>/antrag/", public_views.tester_application, name="tester_application"),
    path("verwaltung/probetraining/<int:pk>/gruppe/", public_views.tester_set_group, name="tester_set_group"),
    path("verwaltung/probetraining/<int:pk>/notiz/", public_views.tester_note, name="tester_note"),
    path("verwaltung/probetraining/gruppen/neu/", public_views.TrialGroupCreateView.as_view(), name="trial_group_create"),
    path("verwaltung/probetraining/gruppen/<int:pk>/", public_views.TrialGroupDetailView.as_view(), name="trial_group_detail"),
    path("verwaltung/probetraining/gruppen/<int:pk>/bearbeiten/", public_views.TrialGroupUpdateView.as_view(), name="trial_group_update"),
    path("verwaltung/probetraining/gruppen/<int:pk>/loeschen/", public_views.TrialGroupDeleteView.as_view(), name="trial_group_delete"),
    path("verwaltung/probetraining/gruppen/<int:pk>/archivieren/", public_views.trial_group_archive, name="trial_group_archive"),
    path("verwaltung/probetraining/gruppen/<int:pk>/email/", public_views.trial_group_email, name="trial_group_email"),
    path("verwaltung/events/", member_views.EventListView.as_view(),name="event_list"),
    path("verwaltung/oeffentliche-events/", public_views.PublicEventListView.as_view(), name="public_event_list"),
    path("verwaltung/email/", views.board_email, name="board_email"),
    path("verwaltung/finanzen/", finance_views.year_overview, name="finance_index"),
    path("verwaltung/finanzen/<int:year>/", finance_views.year_overview, name="finance_year"),
    path("verwaltung/finanzen/<int:year>/kategorien/<int:set_pk>/<str:area>/", finance_views.category_table, name="finance_categories"),
    path("verwaltung/finanzen/<int:year>/kategorien/neues-set/", finance_views.category_set_create, name="finance_category_set_create"),
    path("verwaltung/finanzen/buchung/<int:pk>/bereich/", finance_views.transaction_area, name="finance_transaction_area"),
    path("verwaltung/finanzen/buchung/<int:pk>/kategorie/<int:set_pk>/", finance_views.transaction_category, name="finance_transaction_category"),
    path("verwaltung/finanzen/buchung/<int:pk>/bezeichnung/", finance_views.transaction_description, name="finance_transaction_description"),
    path("verwaltung/finanzen/buchung/<int:pk>/beleg/", finance_views.transaction_receipt, name="finance_transaction_receipt"),
    path("verwaltung/finanzen/buchung/<int:pk>/aufteilen/", finance_views.transaction_split, name="finance_transaction_split"),
    path("verwaltung/finanzen/buchung/<int:pk>/projekt/", finance_views.transaction_project, name="finance_transaction_project"),
    path("verwaltung/finanzen/projekte/", finance_views.project_list, name="finance_projects"),
    path("verwaltung/finanzen/projekte/neu/", finance_views.project_edit, name="finance_project_create"),
    path("verwaltung/finanzen/projekte/<int:pk>/", finance_views.project_edit, name="finance_project_edit"),
    path("verwaltung/finanzen/import/", finance_views.import_transactions, name="finance_import"),
    path("ajax/mitglieder/detail_form/<int:pk>", views.member_detail_form,name="get_member_detail_form"),
    path("ajax/mitglieder/detail_form/<int:pk>/update", views.member_detail_update,name="member_detail_form_update"),
    path("ajax/mitglieder/<int:pk>/aktivieren", views.member_activate, name="member_activate"),
    path("ajax/mitglieder/<int:pk>/weitere_email/löschen", views.delete_additional_email_chair, name="delete_additional_email_chair"),
    path("ajax/mitglieder/<int:pk>/rolle/<str:role>", views.member_role, name="member_role"),
]

# included at the site root (twio_web/urls.py)
urlpatterns = [
    path("vorstand/", include(board_urlpatterns)),
    path("mitglieder/profil/", include("accounts.profile")),
    path("login/", auth_views.LoginView.as_view(template_name="accounts/login.html", authentication_form=LoginForm), name="login"),
    path("logout/", views.TwioLogoutView.as_view(), name="logout"),
    path("passwort_zurücksetzen/", views.TwioPasswordResetView.as_view(template_name="accounts/password_reset.html"), name="password_reset"),
    path("passwort_zurücksetzen/bestätigen/<str:uidb64>/<str:token>/",
         views.TwioPasswordResetConfirmView.as_view(template_name="accounts/password_reset_confirm.html"), name="password_reset_confirm"),
]
