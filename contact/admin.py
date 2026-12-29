from django.contrib import admin

from contact.models import ContactSubmission


@admin.register(ContactSubmission)
class ContactSubmissionAdmin(admin.ModelAdmin):
    """Where staff delete a message when the person who sent it asks for that."""

    list_display = ("email", "name", "site", "created_at")
    search_fields = ("email", "name")
