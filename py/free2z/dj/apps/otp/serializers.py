from rest_framework import serializers


class VerifyOTPSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=10)


class OTPChangedSerializer(serializers.Serializer):
    """Two-factor authentication was turned on or off."""

    message = serializers.CharField()
    other_sessions_ended = serializers.BooleanField(
        help_text=(
            "The account was signed out everywhere except here, and its "
            "connected apps must ask for access again. False when nothing "
            "changed, such as abandoning a setup that was never confirmed."
        ),
    )
    email_confirmation_ended = serializers.BooleanField(
        help_text=(
            "An address was waiting to be confirmed, and the link mailed for "
            "it no longer works. `POST /api/emails/resend` sends a new one."
        ),
    )


class PasswordTokenLoginSerializer(serializers.Serializer):
    """Request body of ``POST /api/token/password/``."""

    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=4096, trim_whitespace=False)
    otp_token = serializers.CharField(
        max_length=10, required=False, allow_blank=True,
        help_text=(
            "The current six-digit TOTP code. Required only for an account "
            "with two-factor authentication enabled; send it after a 401 "
            "whose `code` is `otp_required`."
        ),
    )


class PasswordTokenResponseSerializer(serializers.Serializer):
    token = serializers.CharField()
    expiry = serializers.DateTimeField(allow_null=True)
    username = serializers.CharField()


class PasswordTokenErrorSerializer(serializers.Serializer):
    code = serializers.ChoiceField(choices=[
        "invalid_request",
        "invalid_credentials",
        "otp_required",
        "invalid_otp",
        "otp_attempts_exhausted",
        "password_attempts_exhausted",
        "rate_limited",
        "token_limit_reached",
        "account_inactive",
        "temporarily_unavailable",
    ])
    detail = serializers.CharField()
