from django.urls import path
from .views import SetupOTPView, RetrieveOTPStatusView, EnableOTPView, DisableOTPView


urlpatterns = [
    path('status/', RetrieveOTPStatusView.as_view(), name='mfa_status'),
    path('setup/', SetupOTPView.as_view(), name='setup_mfa'),
    path('enable/', EnableOTPView.as_view(), name='enable_mfa'),
    path('disable/', DisableOTPView.as_view(), name='disable_mfa'),
]
