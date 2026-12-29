// Appointment pieces shared by the patient portal and the staff pages. `base` is "/api/me" for a patient and
// "/api/staff" for staff: the same two-step booking, with the server checking who may do what.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Video } from "lucide-react";
import { useState, type ReactNode } from "react";
import { api } from "@/lib/api";
import { cn, label, usd } from "@/lib/format";
import type { Appointment, Availability, Booking, Cancellation, CancellationTerms, Department, Doctor, Proposal } from "@/lib/types";
import { Alert, Button, Dialog, ErrorMessage, Field, Input, Select, Spinner, StatusBadge } from "./ui";

export type ApiBase = "/api/me" | "/api/staff";

export function useDepartments() {
  return useQuery({ queryKey: ["departments"], queryFn: () => api.get<Department[]>("/api/departments"), staleTime: Infinity });
}

export function useDoctors() {
  return useQuery({
    queryKey: ["doctors"],
    queryFn: async () => (await api.get<{ doctors: Doctor[] }>("/api/doctors")).doctors,
    staleTime: Infinity,
  });
}

// ---------- One appointment ----------

export function AppointmentSummary({ appointment, extra }: { appointment: Appointment; extra?: ReactNode }) {
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{appointment.when}</span>
        <StatusBadge status={appointment.status} />
        {appointment.mode === "telehealth" && (
          <span className="inline-flex items-center gap-1 text-xs text-slate-500">
            <Video className="h-3.5 w-3.5" aria-hidden /> Video visit
          </span>
        )}
      </div>
      <p className="mt-0.5 text-sm text-slate-600">
        {label(appointment.appointment_type)} with {appointment.doctor_name} · {appointment.department} ·{" "}
        {appointment.duration_minutes} min
      </p>
      <p className="mt-0.5 text-xs text-slate-400">
        {appointment.appointment_id}
        {appointment.rescheduled_from_id && ` · moved from ${appointment.rescheduled_from_id}`}
        {appointment.cancellation_fee_usd ? ` · late fee ${usd(appointment.cancellation_fee_usd)}` : ""}
      </p>
      {extra}
    </div>
  );
}

// ---------- Free times ----------

/**
 * Pick a free time: choose a day (or leave it empty for the next free times over two weeks), then click a time.
 */
export function SlotPicker({
  doctorId,
  appointmentType,
  value,
  onChange,
}: {
  doctorId: string;
  appointmentType: string;
  value: string | null;
  onChange: (startsAt: string) => void;
}) {
  const [day, setDay] = useState("");
  const slots = useQuery({
    queryKey: ["availability", doctorId, appointmentType, day],
    queryFn: () =>
      api.get<Availability>(`/api/doctors/${doctorId}/availability`, { appointment_type: appointmentType, day: day || undefined }),
    enabled: Boolean(doctorId && appointmentType),
    staleTime: 0,
  });

  return (
    <div className="space-y-3">
      <Field label="Day" hint="Leave empty to see the next free times.">
        {(id) => <Input id={id} type="date" value={day} onChange={(e) => setDay(e.target.value)} className="max-w-xs" />}
      </Field>
      {slots.isLoading && <Spinner text="Finding free times…" />}
      <ErrorMessage error={slots.error} />
      {slots.data && slots.data.free_slots.length === 0 && (
        <Alert tone="amber">No free times {day ? "that day" : "in the next two weeks"}. Try another day.</Alert>
      )}
      {slots.data && slots.data.free_slots.length > 0 && (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {slots.data.free_slots.map((slot) => (
            <button
              key={slot.starts_at}
              type="button"
              onClick={() => onChange(slot.starts_at)}
              aria-pressed={value === slot.starts_at}
              className={cn(
                "flex items-center gap-2 rounded-md border px-3 py-2 text-left text-sm",
                value === slot.starts_at ? "border-brand-500 bg-brand-50 text-brand-700" : "border-slate-200 hover:border-brand-500",
              )}
            >
              <CalendarClock className="h-4 w-4 shrink-0" aria-hidden />
              {slot.when}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// ---------- Step 2: confirm a proposal ----------

/** Shows what will be booked (and any late fee), with a button that books it. */
export function ProposalReview({
  proposal,
  base,
  onBooked,
  onBack,
}: {
  proposal: Proposal;
  base: ApiBase;
  onBooked: (booking: Booking) => void;
  onBack: () => void;
}) {
  const queries = useQueryClient();
  const confirm = useMutation({
    mutationFn: () => api.post<Booking>(`${base}/booking-proposals/${proposal.proposal_id}/confirm`),
    onSuccess: (booking) => {
      queries.invalidateQueries();
      onBooked(booking);
    },
  });

  return (
    <div className="space-y-4">
      <Alert tone="blue">{proposal.summary}</Alert>
      {proposal.late_fee_usd > 0 && (
        <Alert tone="amber">
          This moves an appointment less than 24 hours before it starts, so a late fee of {usd(proposal.late_fee_usd)} applies.
        </Alert>
      )}
      <ErrorMessage error={confirm.error} />
      <div className="flex gap-2">
        <Button onClick={() => confirm.mutate()} busy={confirm.isPending}>
          Confirm booking
        </Button>
        <Button variant="secondary" onClick={onBack} disabled={confirm.isPending}>
          Back
        </Button>
      </div>
      <p className="text-xs text-slate-400">Nothing is booked until you confirm. This offer is held for a few minutes.</p>
    </div>
  );
}

// ---------- Cancel ----------

export function CancelDialog({ appointment, base, onClose }: { appointment: Appointment | null; base: ApiBase; onClose: () => void }) {
  const queries = useQueryClient();
  const [waiver, setWaiver] = useState("");
  const terms = useQuery({
    queryKey: ["cancellation", base, appointment?.appointment_id],
    queryFn: () => api.get<CancellationTerms>(`${base}/appointments/${appointment!.appointment_id}/cancellation`),
    enabled: Boolean(appointment),
    staleTime: 0,
  });
  const cancel = useMutation({
    mutationFn: () =>
      api.post<Cancellation>(`${base}/appointments/${appointment!.appointment_id}/cancel`, base === "/api/staff" ? { waive_fee_reason: waiver || null } : undefined),
    onSuccess: () => {
      queries.invalidateQueries();
      close();
    },
  });

  function close() {
    setWaiver("");
    cancel.reset();
    onClose();
  }

  const reasons = terms.data?.fee_waiver_reasons ?? [];
  return (
    <Dialog
      open={Boolean(appointment)}
      title="Cancel appointment"
      onClose={close}
      footer={
        <>
          <Button variant="secondary" onClick={close}>
            Keep it
          </Button>
          <Button variant="danger" onClick={() => cancel.mutate()} busy={cancel.isPending} disabled={!terms.data}>
            Cancel appointment
          </Button>
        </>
      }
    >
      {appointment && <AppointmentSummary appointment={appointment} />}
      {terms.isLoading && <Spinner />}
      <ErrorMessage error={terms.error ?? cancel.error} />
      {terms.data &&
        (terms.data.late ? (
          <Alert tone="amber">
            {terms.data.message ??
              `This is less than ${terms.data.notice_hours} hours before the visit, so a late fee of ${usd(terms.data.fee_usd)} applies.`}
          </Alert>
        ) : (
          <Alert tone="green">{terms.data.message ?? "There is no fee for cancelling this appointment."}</Alert>
        ))}
      {terms.data?.late && terms.data.fee_usd > 0 && reasons.length > 0 && (
        <Field label="Waive the fee?" hint="Only for one of the hospital's listed reasons. This is recorded in the audit log.">
          {(id) => (
            <Select id={id} value={waiver} onChange={(e) => setWaiver(e.target.value)}>
              <option value="">No: charge the {usd(terms.data!.fee_usd)} fee</option>
              {reasons.map((reason) => (
                <option key={reason} value={reason}>
                  Yes: {reason}
                </option>
              ))}
            </Select>
          )}
        </Field>
      )}
    </Dialog>
  );
}

// ---------- Reschedule ----------

export function RescheduleDialog({ appointment, base, onClose }: { appointment: Appointment | null; base: ApiBase; onClose: () => void }) {
  const [startsAt, setStartsAt] = useState<string | null>(null);
  const [booked, setBooked] = useState<Booking | null>(null);
  const propose = useMutation({
    mutationFn: () =>
      api.post<Proposal>(`${base}/appointments/${appointment!.appointment_id}/reschedule-proposals`, { starts_at: startsAt }),
  });

  function close() {
    setStartsAt(null);
    setBooked(null);
    propose.reset();
    onClose();
  }

  return (
    <Dialog open={Boolean(appointment)} title="Move appointment" onClose={close}>
      {appointment && !propose.data && !booked && (
        <>
          <AppointmentSummary appointment={appointment} />
          <p className="text-sm text-slate-600">Choose a new time with the same doctor:</p>
          <SlotPicker doctorId={appointment.doctor_id} appointmentType={appointment.appointment_type} value={startsAt} onChange={setStartsAt} />
          <ErrorMessage error={propose.error} />
          <Button onClick={() => propose.mutate()} disabled={!startsAt} busy={propose.isPending}>
            Continue
          </Button>
        </>
      )}
      {propose.data && !booked && (
        <ProposalReview proposal={propose.data} base={base} onBooked={setBooked} onBack={() => propose.reset()} />
      )}
      {booked && (
        <>
          <Alert tone="green">Moved. Your new appointment is {booked.appointment.when}.</Alert>
          {booked.late_fee_usd > 0 && <Alert tone="amber">A late fee of {usd(booked.late_fee_usd)} was charged.</Alert>}
          <Button onClick={close}>Done</Button>
        </>
      )}
    </Dialog>
  );
}
