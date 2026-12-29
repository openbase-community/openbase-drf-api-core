from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User, UserAPNSToken


class CustomUserAdmin(UserAdmin):
    model = User
    list_display = ["email", "first_name", "last_name", "is_staff"]
    readonly_fields = ["date_joined", "delete_this_account"]
    fieldsets = (
        (None, {"fields": ("email", "password", "site", "delete_this_account")}),
        ("Personal info", {"fields": ("first_name", "last_name", "phone_number")}),
        ("Important dates", {"fields": ("date_joined",)}),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "password1", "password2"),
            },
        ),
    )
    ordering = ("-pk",)

    def has_delete_permission(self, request, obj=None):
        """Nobody deletes an account here, one by one or as a list action. It
        would remove the rows alone: Stripe would go on charging, and the
        account's servers would go on running."""
        return False

    @admin.display(description="Delete this account")
    def delete_this_account(self, user):
        return (
            f"Not possible here. Run: manage.py delete_account {user.email} "
            "(it says what would happen, and how to confirm)"
        )


admin.site.register(User, CustomUserAdmin)

admin.site.register(UserAPNSToken)
