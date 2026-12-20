from django.urls import path
from .views import (
    TeamMemberListMessagesView,
    EventGroupListView,
    SendChatMessageView,
    DeleteChatMessageView,
    ConversationMessagesView,
    MarkConversationReadView,
    ChatAttachmentUploadView,
    CallHistoryListView,
)

app_name = "message_team"

urlpatterns = [
    path("team/", TeamMemberListMessagesView.as_view(), name="team-list"),
    path("event-groups/", EventGroupListView.as_view(), name="event-group-list"),
    path("messages/", SendChatMessageView.as_view(), name="send-message"),
    path("messages/<int:pk>/", DeleteChatMessageView.as_view(), name="delete-message"),
    path("upload/", ChatAttachmentUploadView.as_view(), name="upload-attachment"),
    path("conversations/<uuid:pk>/messages/", ConversationMessagesView.as_view(), name="conversation-messages"),
    path("conversations/<uuid:pk>/read/", MarkConversationReadView.as_view(), name="conversation-read"),
    path("call-history/", CallHistoryListView.as_view(), name="call-history"),
]
