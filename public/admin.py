from django.contrib import admin
from .models import PublicEvent, EventParticipant, PublicEventParticipantMerch, EventMerch, Tester
from trainer.models import TrainingSessionEntry, TrainingSessionInvoice

# Register your models here.
admin.site.register(PublicEvent)
admin.site.register(EventParticipant)
admin.site.register(EventMerch)
admin.site.register(PublicEventParticipantMerch)
admin.site.register(Tester)
admin.site.register(TrainingSessionEntry)
admin.site.register(TrainingSessionInvoice)