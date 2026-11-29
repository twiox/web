"""E-mails from the website to many people at once: a trainer to a training group, the board to the
members, the orga to the participants of an event.

Everyone gets an own e-mail (to the own address and the additional ones, e.g. a parent's), the board
gets a copy. The e-mails are built in the request (templates, database) and sent one at a time in a
background thread: sending to all members takes longer than a web request may (gunicorn's timeout),
and the page shouldn't wait for it. The mail server is reached before the thread starts, so "server
down" still shows as an error in the form and nothing is sent. Addresses the server refuses while
sending are logged and reported to the board; bounces come back to DEFAULT_FROM_EMAIL.

The form (EmailForm) and the page (members/email_form.html) are shared as well: subject with the
fixed prefix, message below a fixed greeting, recipients as chips that can be removed.
"""
import html as html_lib
import logging
import re
import threading

from django import forms
from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from accounts.forms import MdcFormMixin
from .models import AdditionalEmail, Trainer

logger = logging.getLogger(__name__)

# in front of every subject, so members see in their inbox where the e-mail comes from; shown in the form too
EMAIL_PREFIX = "Twio X e.V. | "
EMAIL_TEMPLATE = "members/emails/bulk_email.html"


def html_to_text(html):
    """The plain-text version for mail apps without HTML: line and paragraph breaks kept, tags dropped."""
    text = re.sub(r"<br\s*/?>\s*", "\n", html)
    text = re.sub(r"<hr\s*/?>", "\n\n___\n\n", text)  # the line above the club footer
    text = re.sub(r"</(p|li|ul|h\d)>", "\n\n", text)
    # without the indentation of the HTML source
    text = "\n".join(line.strip() for line in html_lib.unescape(strip_tags(text)).splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_email(subject, template, context, to, reply_to=None):
    """An HTML e-mail with a plain-text version for mail apps without HTML."""
    html = render_to_string(template, context)
    message = EmailMultiAlternatives(subject, html_to_text(html), settings.DEFAULT_FROM_EMAIL, to, reply_to=reply_to)
    message.attach_alternative(html, "text/html")
    return message


def user_addresses(users, trainer_address=False):
    """{user pk: [addresses]}: the own address and the additional ones; with trainer_address also the
    public trainer address of active trainers."""
    users = list(users)
    found = {user.pk: [user.email] for user in users}
    for user_id, email in AdditionalEmail.objects.filter(user__in=users).values_list("user", "email"):
        found[user_id].append(email)
    if trainer_address:
        for user_id, email in Trainer.objects.filter(user__in=users, active=True).values_list("user", "trainer_email"):
            found[user_id].append(email)
    return {pk: list(dict.fromkeys(e.strip() for e in emails if e and e.strip())) for pk, emails in found.items()}


def trainer_copies(trainers):
    """The copies besides the recipients: the board (TO_EMAIL) and the given trainers, with their public
    trainer address. Trainers without one are skipped, with a hint for the form. Returns (info_to, hints)."""
    info_to, hints = [("Vorstand", settings.TO_EMAIL)], []
    for trainer in sorted(set(trainers), key=lambda t: t.user.first_name):
        address = (trainer.trainer_email or "").strip()
        if address:
            info_to.append((trainer.user.get_full_name(), address))
        else:
            hints.append(f"{trainer.user.get_full_name()} hat keine öffentliche Trainer-E-Mail-Adresse und bekommt die E-Mail nicht.")
    unique = {}
    for name, address in info_to:
        unique.setdefault(address, name)  # e.g. a trainer whose public address is the club address
    return [(name, address) for address, name in unique.items()], hints


def reply_addresses(user):
    """Replies go to the board and to the sender's public trainer address, if there is one. An address
    with special characters before the @ stays out: it would empty the whole Reply-To header.
    Returns (reply_to, hints for the form)."""
    reply_to, hints = [settings.TO_EMAIL], []
    own = getattr(user, "trainer", None)
    own_address = (own.trainer_email or "").strip() if own else ""
    if not own_address:
        # the board gets the replies through TO_EMAIL anyway, so only trainers need the hint
        if own:
            hints.append("Du hast keine öffentliche Trainer-E-Mail-Adresse, Antworten gehen deshalb nur an den Vorstand."
                         " Du kannst sie unter „Meine Daten“ eintragen.")
    elif not own_address.isascii():
        hints.append(f"Deine Adresse {own_address} enthält Sonderzeichen und kann nicht als Antwortadresse eingetragen werden.")
    else:
        reply_to.append(own_address)
    return list(dict.fromkeys(reply_to)), hints


def send_each(connection, mails):
    """Sends the e-mails one at a time, so a refused address (e.g. with an umlaut) only misses that one.
    mails: (label, message) pairs; returns the labels whose e-mail could not be sent."""
    failed = []
    for label, message in mails:
        try:
            connection.send_messages([message])
        except Exception:
            logger.exception("e-mail to %s failed", label)
            failed.append(label)
            connection.close()  # opened again for the next one, in case the error broke the connection
    return failed


def send_in_background(subject, mails, copies):
    """Sends mails (to the recipients) and then copies (board, trainers) in a thread, both as (label,
    message) pairs. Raises if the mail server can't be reached: then nothing is sent.

    If no recipient got it, the copies aren't sent either; if some failed, the board gets a note
    which ones. The thread doesn't use the database, everything is built before."""
    connection = get_connection()
    connection.open()

    def run():
        try:
            failed = send_each(connection, mails)
            if mails and len(failed) == len(mails):
                logger.error("e-mail %r: no recipient could be reached, copies not sent", subject)
                return
            failed += send_each(connection, copies)
            if failed:
                note = (f"Die E-Mail „{subject}“ konnte nicht an alle gesendet werden. Nicht erhalten haben sie:\n\n"
                        + "\n".join(failed) + "\n\nMeist ist die Adresse falsch geschrieben oder enthält Sonderzeichen.")
                send_each(connection, [("Vorstand", EmailMultiAlternatives(
                    EMAIL_PREFIX + "E-Mail nicht zugestellt", note, settings.DEFAULT_FROM_EMAIL, [settings.TO_EMAIL]))])
        except Exception:
            logger.exception("sending e-mail %r failed", subject)
        finally:
            connection.close()

    thread = threading.Thread(target=run, name="bulk-email")
    thread.start()
    return thread


def recipient(key, name, addresses, on=True, **attrs):
    """One chip of the form: key is what the form posts, attrs become data-attributes (for filters)."""
    return {"key": str(key), "name": name, "addresses": addresses, "on": on, "attrs": attrs}


class EmailForm(MdcFormMixin, forms.Form):
    """Subject and message; the recipients and the copies are offered by the view and can be removed
    as chips in the form. Only offered keys are accepted, so an edited form can't add anyone."""

    subject = forms.CharField(label="Betreff", max_length=150)
    body = forms.CharField(label="Nachricht", widget=forms.Textarea)
    recipients = forms.MultipleChoiceField(required=False, widget=forms.MultipleHiddenInput)
    info_to = forms.MultipleChoiceField(required=False, widget=forms.MultipleHiddenInput)

    def __init__(self, *args, recipients=(), info_to=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["recipients"].choices = [(r["key"], r["name"]) for r in recipients if r["addresses"]]
        self.fields["info_to"].choices = [(address, name) for name, address in info_to]

    def clean(self):
        cleaned_data = super().clean()
        if not cleaned_data.get("recipients") and not cleaned_data.get("info_to") and "recipients" not in self.errors:
            raise forms.ValidationError("Niemand mehr ausgewählt – bitte mindestens eine*n Empfänger*in drinlassen.")
        return cleaned_data


def email_page(request, form, recipients, info_to, reply_to, hints, **context):
    """Context for members/email_form.html. After a failed post, the chips are in the state they were sent;
    context: title, intro, greeting, reason (the line why someone gets the e-mail), breadcrumbs …"""
    posted = form.is_bound
    kept = set(form.data.getlist("recipients")) if posted else None
    kept_info = set(form.data.getlist("info_to")) if posted else None
    for r in recipients:
        r["on"] = bool(r["addresses"]) and (r["key"] in kept if posted else r["on"])
    return {
        "form": form,
        "prefix": EMAIL_PREFIX,
        "sender": request.user.get_full_name(),
        "recipients": recipients,
        "info_to": [(name, address, address in kept_info if posted else True) for name, address in info_to],
        "reply_to": reply_to,
        "address_hints": hints,
        **context,
    }


def send_form(request, form, recipients, info_to, reply_to, *, greeting, reason, count_missing=True):
    """Sends a valid form: one e-mail per chosen recipient, then the copies. Returns the text for the
    message shown afterwards, or None if the mail server couldn't be reached (then nothing was sent).
    count_missing: mention the recipients without an address (not where filters leave people out anyway)."""
    subject = EMAIL_PREFIX + form.cleaned_data["subject"]
    context = {"greeting": greeting, "body": form.cleaned_data["body"], "sender": request.user.get_full_name(), "reason": reason}
    chosen = set(form.cleaned_data["recipients"])
    selected = [r for r in recipients if r["key"] in chosen and r["addresses"]]
    # every address gets the e-mail once, e.g. a parent's address with two children in the club
    seen, mails, copies = set(), [], []
    for label, addresses, out in [(r["name"], r["addresses"], mails) for r in selected] + [(a, [a], copies) for a in form.cleaned_data["info_to"]]:
        new = [a for a in addresses if a.lower() not in seen]
        seen.update(a.lower() for a in new)
        if new:
            out.append((label, html_email(subject, EMAIL_TEMPLATE, context, new, reply_to)))
    try:
        send_in_background(subject, mails, copies)
    except Exception:
        logger.exception("mail server not reachable")
        return None
    missing = count_missing and sum(1 for r in recipients if not r["addresses"])
    text = f"E-Mail an {len(selected)} Empfänger*innen wird gesendet"
    if missing:
        text += f" ({missing} ohne E-Mail-Adresse)"
    return text
