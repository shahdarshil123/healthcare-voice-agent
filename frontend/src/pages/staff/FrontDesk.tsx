import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AppointmentSummary } from "@/components/appointments";
import { BookingWizard } from "@/components/BookingWizard";
import { Alert, Button, Card, CardHeader, ErrorMessage, Input, PageHeader, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import type { Booking, Page, PatientRow } from "@/lib/types";
import { useDebounced } from "./Patients";

/** Booking at the front desk or by phone: find the patient, then book for them with the patient's own rules. */
export function FrontDeskPage() {
  const [params, setParams] = useSearchParams();
  const patientId = params.get("patient");
  const [text, setText] = useState("");
  const [booked, setBooked] = useState<Booking | null>(null);
  const q = useDebounced(text.trim());

  const found = useQuery({
    queryKey: ["patients", q, 0],
    queryFn: () => api.get<Page<PatientRow>>("/api/staff/patients", { q, limit: 8 }),
    enabled: !patientId && q.length >= 2,
  });
  const patient = useQuery({
    queryKey: ["patient", patientId],
    queryFn: () => api.get<PatientRow>(`/api/staff/patients/${patientId}`),
    enabled: Boolean(patientId),
  });

  const choose = (id: string | null) => {
    setBooked(null);
    setParams(id ? { patient: id } : {});
  };

  return (
    <>
      <PageHeader title="Front-desk booking" description="Book for a patient who calls or visits. The audit log records that you booked it." />
      {!patientId && (
        <Card className="max-w-xl">
          <CardHeader title="1. Find the patient" />
          <div className="space-y-3 p-5">
            <Input placeholder="Name, patient ID or date of birth" aria-label="Find patient" value={text} onChange={(e) => setText(e.target.value)} autoFocus />
            {found.isLoading && <Spinner />}
            <ErrorMessage error={found.error} />
            <ul className="divide-y divide-slate-100">
              {found.data?.items.map((p) => (
                <li key={p.patient_id} className="flex items-center justify-between py-2 text-sm">
                  <span>
                    <span className="font-medium">
                      {p.first_name} {p.last_name}
                    </span>{" "}
                    <span className="text-slate-500">
                      · {p.patient_id} · born {p.date_of_birth}
                    </span>
                  </span>
                  <Button size="sm" variant="secondary" onClick={() => choose(p.patient_id)}>
                    Choose
                  </Button>
                </li>
              ))}
            </ul>
            {found.data?.items.length === 0 && <p className="text-sm text-slate-500">No patient matches.</p>}
          </div>
        </Card>
      )}

      {patientId && (
        <div className="space-y-4">
          <ErrorMessage error={patient.error} />
          {patient.data && (
            <Alert tone="blue">
              Booking for{" "}
              <strong>
                {patient.data.first_name} {patient.data.last_name}
              </strong>{" "}
              ({patient.data.patient_id}, born {patient.data.date_of_birth}).{" "}
              <button className="underline" onClick={() => choose(null)}>
                Change patient
              </button>
            </Alert>
          )}
          {booked ? (
            <Card className="space-y-4 p-5">
              <Alert tone="green">Booked.</Alert>
              <AppointmentSummary appointment={booked.appointment} />
              <div className="flex gap-2">
                <Link to={`/staff/patients/${patientId}`}>
                  <Button>Open patient record</Button>
                </Link>
                <Button variant="secondary" onClick={() => choose(null)}>
                  Book for someone else
                </Button>
              </div>
            </Card>
          ) : (
            <BookingWizard key={patientId} base="/api/staff" fixedPatientId={patientId} onBooked={setBooked} />
          )}
        </div>
      )}
    </>
  );
}
