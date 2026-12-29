from django.contrib.auth import get_user_model
from django.db import transaction
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, status
from rest_framework import serializers as drf_serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from . import serializers
from .account_deletion import delete_account
from .models import (
    UserAPNSToken,
)

User = get_user_model()


class UserDetail(generics.RetrieveAPIView):
    serializer_class = serializers.UserSerializer

    def get_object(self):
        return self.request.user


class APNSView(APIView):
    """
    View for registering and unregistering APNS devices for push notifications.
    """

    @extend_schema(
        request=inline_serializer(
            name="APNSDeviceTokenRequest",
            fields={"token": drf_serializers.CharField()},
        ),
        responses={
            200: inline_serializer(
                name="MessageResponse",
                fields={"message": drf_serializers.CharField()},
            ),
            400: inline_serializer(
                name="ErrorResponse",
                fields={"error": drf_serializers.CharField()},
            ),
        },
    )
    def post(self, request):
        user = request.user
        token = request.data.get("token")
        if not token:
            return Response(
                {"error": "Device token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            had_token = UserAPNSToken.objects.filter(user=user).exists()
            UserAPNSToken.objects.filter(user=user).exclude(token=token).delete()
            UserAPNSToken.objects.update_or_create(
                token=token,
                defaults={"user": user},
            )

        return Response(
            {
                "message": (
                    "Device token updated successfully."
                    if had_token
                    else "Device token registered successfully."
                )
            },
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=None,
        responses={
            200: inline_serializer(
                name="APNSDeviceTokenDeleteResponse",
                fields={"message": drf_serializers.CharField()},
            ),
        },
    )
    def delete(self, request):
        UserAPNSToken.objects.filter(user=request.user).delete()
        return Response(
            {"message": "Device token unregistered successfully."},
            status=status.HTTP_200_OK,
        )


class DeleteUserView(APIView):
    # Commonly known as "delete-account". Removes the user and everything the
    # account holds, inside and outside the database: see account_deletion.py.

    @extend_schema(
        request=inline_serializer(
            name="DeleteUserRequest",
            fields={
                "confirm": drf_serializers.CharField(),
                "accept_objections": drf_serializers.ListField(
                    child=drf_serializers.CharField(),
                    required=False,
                    help_text="The objections of the 409 answer, word for word, "
                    "once the owner has agreed to them.",
                ),
            },
        ),
        responses=inline_serializer(
            name="DeleteUserResponse",
            fields={"message": drf_serializers.CharField()},
        ),
    )
    def post(self, request):
        payload = request.data
        confirm = payload.get("confirm")
        if not confirm or confirm != "yes":
            msg = "Key 'confirm' is required. Must be set to 'yes'"
            raise ValidationError(msg)
        accepted = payload.get("accept_objections", [])
        if not isinstance(accepted, list):
            msg = "Key 'accept_objections' must be a list of the objections."
            raise ValidationError(msg)
        delete_account(request.user, accepted=accepted)
        return Response({"message": "Account deleted successfully."})
