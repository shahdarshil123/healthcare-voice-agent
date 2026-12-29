"""Two-step booking: propose an appointment, then confirm it. Also used to RESCHEDULE an appointment.

1. propose_booking() (or propose_reschedule()) checks every booking rule and that the slot is free right now,
   then saves the exact details as a proposal with a random ID. NOTHING is booked yet. The website shows the
   summary (the AI assistant reads it out), including any late fee for a reschedule.
2. confirm_booking() books exactly those saved details, and only for the person who proposed them.
   For a reschedule it also cancels the old appointment, in the SAME transaction: if the new time was taken in the
   meantime, nothing changes and the old appointment is kept.

Why two steps: with a single create_appointment(..., confirmed=True), an LLM could "confirm" on the user's behalf
just by setting the flag. Here, booking needs a proposal ID that only exists after a summary was produced. The
details can't change between the two steps, because the confirmation carries only the ID, not the details.

The proposal ID is also the idempotency key, so confirming twice (e.g. after a timeout) books once.
Proposals are kept in the database for PROPOSAL_MINUTES, so they survive a server restart.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.appointments import (
    HOSPITAL_TIME_ZONE,
    Actor,
    AppointmentError,
    SlotUnavailable,
    authorize,
    cancellation_terms,
    check_booking_rules,
    create_appointment,
    find_doctor_and_type,
    get_doctor_availability,
    mark_cancelled,
)
from app.audit import RequestInfo, record
from app.models import Appointment, BookingProposal

PROPOSAL_MINUTES = 10


class ProposalNotFound(AppointmentError):
    status_code = 404
    code = "proposal_not_found"


@dataclass(frozen=True)
class Proposal:  # pylint: disable=too-many-instance-attributes  # a record of every detail that will be booked
    """An appointment that passed every check but is NOT booked yet."""

    proposal_id: str
    proposed_by: str  # the actor's patient ID: only they can confirm it
    patient_id: str
    doctor_id: str
    doctor_name: str
    department_name: str
    appointment_type: str
    duration_minutes: int
    starts_at: datetime
    mode: str
    expires_at: datetime
    replaces_appointment_id: str | None = None
    late_fee_usd: int = 0  # for a reschedule: the late fee that confirming would charge on the old appointment


@dataclass(frozen=True)
class BookingResult:
    appointment: Appointment
    replaced: Appointment | None = None  # for a reschedule: the old appointment, now cancelled
    late_fee_usd: int = 0


def propose_booking(session: Session, actor: Actor, *, patient_id: str, doctor_id: str, appointment_type: str,
                    starts_at: datetime, now: datetime, mode: str = "in_person",
                    replacing: Appointment | None = None, late_fee_usd: int = 0) -> Proposal:
    # pylint: disable=too-many-locals  # each local is one checked detail of the proposal
    """Check a booking without making it, and save it as a proposal. Raises the AppointmentErrors booking would.

    The caller commits (the proposal is saved in the caller's transaction).
    """
    if starts_at.tzinfo is None or now.tzinfo is None:
        raise ValueError("starts_at and now must include a time zone")
    authorize(session, actor, patient_id, now)
    doctor, department, kind = find_doctor_and_type(session, doctor_id, appointment_type)
    # For a reschedule the old appointment will be cancelled, so it doesn't count towards the booking limit.
    ignore = replacing.id if replacing is not None else None
    check_booking_rules(session, patient_id=patient_id, doctor=doctor, department=department, kind=kind,
                        starts_at=starts_at, mode=mode, now=now, ignore_appointment_id=ignore)

    # The slot checks the database makes at booking time, done early so the user isn't asked to confirm a
    # time that's already taken. They're repeated when the booking is confirmed.
    day = starts_at.astimezone(HOSPITAL_TIME_ZONE).date()
    free = get_doctor_availability(session, doctor_id=doctor.id, appointment_type=appointment_type, day=day,
                                   now=now, ignore_appointment_id=ignore).slots
    if starts_at not in free:
        raise SlotUnavailable(f"{doctor.name} already has an appointment at that time.")
    ends_at = starts_at + timedelta(minutes=kind.duration_minutes)
    clash = session.scalar(select(Appointment.id).where(
        Appointment.patient_id == patient_id, Appointment.status == "booked", Appointment.id != (ignore or ""),
        Appointment.starts_at < ends_at, Appointment.ends_at > starts_at))
    if clash is not None:
        raise SlotUnavailable("You already have another appointment at that time.")

    session.execute(delete(BookingProposal).where(BookingProposal.expires_at <= now))  # tidy up old ones
    saved = BookingProposal(
        id=f"prop-{secrets.token_urlsafe(16)}", proposed_by_patient_id=actor.patient_id, patient_id=patient_id,
        doctor_id=doctor.id, appointment_type=appointment_type, duration_minutes=kind.duration_minutes,
        starts_at=starts_at, mode=mode, replaces_appointment_id=ignore,
        expires_at=now + timedelta(minutes=PROPOSAL_MINUTES),
    )
    session.add(saved)
    session.flush()
    return Proposal(
        proposal_id=saved.id, proposed_by=actor.patient_id, patient_id=patient_id, doctor_id=doctor.id,
        doctor_name=doctor.name, department_name=department.name, appointment_type=appointment_type,
        duration_minutes=kind.duration_minutes, starts_at=starts_at, mode=mode, expires_at=saved.expires_at,
        replaces_appointment_id=ignore, late_fee_usd=late_fee_usd,
    )


def propose_reschedule(session: Session, actor: Actor, *, appointment_id: str, starts_at: datetime,
                       now: datetime, mode: str | None = None) -> Proposal:
    """Propose moving a booked appointment to a new time (same doctor, same appointment type).

    The proposal says what the move will cost: the clinic counts a late reschedule as a late cancellation.
    """
    terms = cancellation_terms(session, actor, appointment_id, now)
    old = terms.appointment
    if starts_at == old.starts_at and (mode or old.mode) == old.mode:
        raise SlotUnavailable("That is the appointment's current time. Please choose a different time.")
    return propose_booking(session, actor, patient_id=old.patient_id, doctor_id=old.doctor_id,
                           appointment_type=old.appointment_type, starts_at=starts_at, now=now,
                           mode=mode or old.mode, replacing=old, late_fee_usd=terms.fee_usd)


def confirm_booking(session: Session, actor: Actor, proposal_id: str, now: datetime, *,
                    info: RequestInfo | None = None) -> BookingResult:
    """Book exactly what was proposed (and, for a reschedule, cancel the old appointment). The caller commits.

    Every rule is checked again, since the slot may have gone meanwhile. Written to the audit log, in the same
    transaction, whichever channel (website or AI tools) asked.
    """
    # The same proposal confirmed again (e.g. a retry after a timeout): return the first booking.
    earlier = session.scalar(select(Appointment).where(Appointment.idempotency_key == proposal_id))
    if earlier is not None and earlier.booked_by_patient_id == actor.patient_id:
        replaced = session.get(Appointment, earlier.rescheduled_from_id) if earlier.rescheduled_from_id else None
        return BookingResult(earlier, replaced, (replaced.cancellation_fee_usd or 0) if replaced else 0)

    proposal = session.get(BookingProposal, proposal_id)
    # Someone else's proposal is reported as not found, like someone else's appointment.
    if proposal is None or proposal.proposed_by_patient_id != actor.patient_id or now >= proposal.expires_at:
        raise ProposalNotFound("That booking proposal doesn't exist or has expired. Please check the time again.")

    with session.begin_nested():  # all or nothing: if booking the new time fails, the old one isn't cancelled
        replaced, fee = None, 0
        if proposal.replaces_appointment_id:
            terms = cancellation_terms(session, actor, proposal.replaces_appointment_id, now)
            replaced, fee = terms.appointment, terms.fee_usd
            mark_cancelled(replaced, now, fee)
            session.flush()  # the old time is free from here on, so the new one may overlap it
        appointment = create_appointment(session, actor, patient_id=proposal.patient_id,
                                         doctor_id=proposal.doctor_id, appointment_type=proposal.appointment_type,
                                         starts_at=proposal.starts_at, now=now, mode=proposal.mode,
                                         idempotency_key=proposal.id)
        if replaced is not None:
            appointment.rescheduled_from_id = replaced.id
        session.delete(proposal)  # used up

    if replaced is None:
        record(session, "appointment.create", actor_user_id=actor.user_id, target_type="appointment",
               target_id=appointment.id, info=info, patient_id=appointment.patient_id)
    else:
        record(session, "appointment.reschedule", actor_user_id=actor.user_id, target_type="appointment",
               target_id=appointment.id, info=info, patient_id=appointment.patient_id, replaced=replaced.id,
               late_fee_usd=fee)
    session.flush()
    return BookingResult(appointment, replaced, fee)
