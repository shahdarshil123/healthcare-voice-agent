import { useMutation } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import { label } from "@/lib/format";
import type { Booking, Mode, Proposal } from "@/lib/types";
import { ProposalReview, SlotPicker, useDepartments, useDoctors, type ApiBase } from "./appointments";
import { Alert, Button, Card, CardHeader, ErrorMessage, Field, Select, Spinner } from "./ui";

/**
 * Booking in two steps, like the assistant does it: (1) choose department, doctor, visit type and a free time, and
 * ask the server for a PROPOSAL (it checks every rule but books nothing); (2) review it and confirm.
 * Patients book for themselves or their children; staff book for the patient given in `patientId`.
 */
export function BookingWizard({
  base,
  patientChoices,
  fixedPatientId,
  onBooked,
}: {
  base: ApiBase;
  patientChoices?: { patient_id: string; name: string }[];
  fixedPatientId?: string;
  onBooked: (booking: Booking) => void;
}) {
  const departments = useDepartments();
  const doctors = useDoctors();
  const [departmentId, setDepartmentId] = useState("");
  const [doctorId, setDoctorId] = useState("");
  const [appointmentType, setAppointmentType] = useState("");
  const [mode, setMode] = useState<Mode>("in_person");
  const [forPatient, setForPatient] = useState(patientChoices?.[0]?.patient_id ?? "");
  const [startsAt, setStartsAt] = useState<string | null>(null);

  const department = departments.data?.find((d) => d.department_id === departmentId);
  const doctorsHere = useMemo(() => doctors.data?.filter((d) => d.department_id === departmentId) ?? [], [doctors.data, departmentId]);
  const doctor = doctorsHere.find((d) => d.doctor_id === doctorId);

  const propose = useMutation({
    mutationFn: () => {
      const patientId = fixedPatientId ?? (forPatient || undefined);
      return api.post<Proposal>(`${base}/booking-proposals`, {
        doctor_id: doctorId,
        appointment_type: appointmentType,
        starts_at: startsAt,
        mode,
        ...(patientId ? { patient_id: patientId } : {}),
      });
    },
  });

  if (departments.isLoading || doctors.isLoading) return <Spinner />;

  if (propose.data) {
    return (
      <Card>
        <CardHeader title="Check and confirm" />
        <div className="p-5">
          <ProposalReview proposal={propose.data} base={base} onBooked={onBooked} onBack={() => propose.reset()} />
        </div>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader title="Choose a visit" description="Only free times are shown; the server checks again before booking." />
      <div className="space-y-5 p-5">
        <ErrorMessage error={departments.error ?? doctors.error} />
        {patientChoices && patientChoices.length > 1 && (
          <Field label="Who is the visit for?">
            {(id) => (
              <Select id={id} value={forPatient} onChange={(e) => setForPatient(e.target.value)}>
                {patientChoices.map((choice) => (
                  <option key={choice.patient_id} value={choice.patient_id}>
                    {choice.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Department">
            {(id) => (
              <Select
                id={id}
                value={departmentId}
                onChange={(e) => (setDepartmentId(e.target.value), setDoctorId(""), setAppointmentType(""), setStartsAt(null), setMode("in_person"))}
              >
                <option value="">Choose…</option>
                {departments.data?.map((d) => (
                  <option key={d.department_id} value={d.department_id}>
                    {d.name}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Doctor">
            {(id) => (
              <Select id={id} value={doctorId} disabled={!departmentId} onChange={(e) => (setDoctorId(e.target.value), setStartsAt(null))}>
                <option value="">Choose…</option>
                {doctorsHere.map((d) => (
                  <option key={d.doctor_id} value={d.doctor_id}>
                    {d.name} · {d.languages.join(", ")}
                    {d.accepting_new_patients ? "" : " · not taking new patients"}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="Type of visit">
            {(id) => (
              <Select id={id} value={appointmentType} disabled={!department} onChange={(e) => (setAppointmentType(e.target.value), setStartsAt(null))}>
                <option value="">Choose…</option>
                {department?.appointment_types.map((t) => (
                  <option key={t.type} value={t.type}>
                    {label(t.type)} ({t.duration_minutes} min)
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label="How">
            {(id) => (
              <Select id={id} value={mode} disabled={!department?.telehealth_available} onChange={(e) => setMode(e.target.value as Mode)}>
                <option value="in_person">In person</option>
                {department?.telehealth_available && <option value="telehealth">Video visit</option>}
              </Select>
            )}
          </Field>
        </div>
        {doctor && !doctor.accepting_new_patients && appointmentType === "new_patient" && (
          <Alert tone="amber">{doctor.name} isn't taking new patients. Choose another doctor.</Alert>
        )}
        {doctorId && appointmentType && (
          <SlotPicker doctorId={doctorId} appointmentType={appointmentType} value={startsAt} onChange={setStartsAt} />
        )}
        <ErrorMessage error={propose.error} />
        <Button onClick={() => propose.mutate()} disabled={!startsAt} busy={propose.isPending}>
          Continue
        </Button>
      </div>
    </Card>
  );
}
