from django.urls import path
from rest_framework_simplejwt.views import TokenRefreshView
from .views import (
    RegisterView,
    LoginView,
    LogoutView,
    VerifyEmailView,
    PasswordResetRequestView,
    PasswordResetOTPVerifyView,
    ChangePasswordView,
    GoogleLogin,
    AppleLogin,
    ResendOTPView,
    PasswordResetConfirmView,
    AccountSoftDeleteView,
    AccountRestoreView,
    ProfileUpdateView,
    VerifyEmailChangeView,
    SocialAuthView,
    UserProfileGenericView,
    ParmanentAccountDeleteView,
    DeleteUserDataView,
    RegisterDeviceTokenView,
)

urlpatterns = [
    # Authentication endpoints
    path("register/", RegisterView.as_view(), name="register"),
    path("verify-email/", VerifyEmailView.as_view(), name="verify-email"),
    path("resend-otp/", ResendOTPView.as_view(), name="resend-otp"),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),

    # Password management
    path(
        "password/reset-request/",
        PasswordResetRequestView.as_view(),
        name="password-reset-request",
    ),
    path(
        "password/reset-verify-otp/",
        PasswordResetOTPVerifyView.as_view(),
        name="password-reset-verify-otp",
    ),
    path(
        "password/reset-confirm/",
        PasswordResetConfirmView.as_view(),
        name="password-reset-confirm-view",
    ),
    path("password/change/", ChangePasswordView.as_view(), name="password-change"),

    # Social Auth
    path("google/login/", GoogleLogin.as_view(), name="google_login"),
    path("apple/login/", AppleLogin.as_view(), name="apple_login"),
    path("social-auth/", SocialAuthView.as_view(), name="social-auth"),
    path("social-login/", SocialAuthView.as_view(), name="social-login"),

    # Account management & Data deletion (Apple / Google Store compliance)
    path("account/delete/", AccountSoftDeleteView.as_view(), name="account-delete"),
    path("account/parmanent/delete/", ParmanentAccountDeleteView.as_view(), name="parmanent-delete"),
    path("delete-user-data/", DeleteUserDataView.as_view(), name="delete-user-data"),
    path("user/delete/", DeleteUserDataView.as_view(), name="user-delete-alias"),
    path("account/restore/", AccountRestoreView.as_view(), name="account-restore"),

    # Profile endpoints
    path("profile/update/", ProfileUpdateView.as_view(), name="profile-update"),
    path("profile/", UserProfileGenericView.as_view(), name="user-profile"),
    path("device-token/", RegisterDeviceTokenView.as_view(), name="register-device-token"),
    path(
        "profile/verify-email-change/",
        VerifyEmailChangeView.as_view(),
        name="verify-email-change",
    ),
]
