import { useQuery } from "@tanstack/react-query";
import { CalendarPlus } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { AppointmentSummary, CancelDialog, RescheduleDialog } from "@/components/appointments";
import { Badge, Button, Card, CardHeader, Empty, ErrorMessage, PageHeader, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { Appointment, PatientDetail } from "@/lib/types";

function Row({ name, children }: { name: string; children: React.ReactNode }) {
  return (
    <div className="flex justify-between gap-4 py-1.5 text-sm">
      <dt className="text-slate-500">{name}</dt>
      <dd className="text-right text-slate-900">{children}</dd>
    </div>
  );
}

export function PatientDetailPage() {
  const { patientId } = useParams();
  const [cancelling, setCancelling] = useState<Appointment | null>(null);
  const [moving, setMoving] = useState<Appointment | null>(null);
  const record = useQuery({
    queryKey: ["patient", patientId],
    queryFn: () => api.get<PatientDetail>(`/api/staff/patients/${patientId}`),
  });

  if (record.isLoading) return <Spinner />;
  if (!record.data) return <ErrorMessage error={record.error} />;
  const p = record.data;

  return (
    <>
      <PageHeader
        title={`${p.first_name} ${p.last_name}`}
        description={`${p.patient_id} · age ${p.age}`}
        action={
          <Link to={`/staff/book?patient=${p.patient_id}`}>
            <Button>
              <CalendarPlus className="h-4 w-4" /> Book for this patient
            </Button>
          </Link>
        }
      />
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6">
          <Card>
            <CardHeader title="Details" />
            <dl className="px-5 py-3">
              <Row name="Born">{p.date_of_birth}</Row>
              <Row name="Phone">{p.phone}</Row>
              <Row name="Email">{p.email}</Row>
              <Row name="Language">{p.preferred_language}</Row>
              <Row name="Insurance">
                {p.insurance_plan ?? "Self-pay"}{" "}
                {p.insurance_plan && (p.insurance_accepted ? <Badge tone="green">accepted</Badge> : <Badge tone="amber">not accepted</Badge>)}
              </Row>
              {p.insurance_member_id && <Row name="Member ID">{p.insurance_member_id}</Row>}
              {p.guardian_id && (
                <Row name="Guardian">
                  <Link to={`/staff/patients/${p.guardian_id}`} className="text-brand-600 hover:underline">
                    {p.guardian_id}
                  </Link>
                </Row>
              )}
              {p.dependents.map((child) => (
                <Row key={child.patient_id} name="Child">
                  <Link to={`/staff/patients/${child.patient_id}`} className="text-brand-600 hover:underline">
                    {child.first_name} {child.last_name}
                  </Link>
                </Row>
              ))}
            </dl>
          </Card>
          <Card>
            <CardHeader title="Online account" />
            <dl className="px-5 py-3">
              {p.account ? (
                <>
                  <Row name="Email">{p.account.email}</Row>
                  <Row name="Status">
                    {!p.account.is_active ? <Badge tone="red">disabled</Badge> : p.account.locked ? <Badge tone="amber">locked</Badge> : <Badge tone="green">active</Badge>}
                  </Row>
                  <Row name="Last sign-in">{dateTime(p.account.last_login_at)}</Row>
                </>
              ) : (
                <p className="text-sm text-slate-500">No account yet. The patient can create one with their patient ID and date of birth.</p>
              )}
            </dl>
          </Card>
        </div>
        <Card className="lg:col-span-2">
          <CardHeader title="Upcoming appointments" />
          {p.upcoming.length === 0 && <Empty>None.</Empty>}
          <ul className="divide-y divide-slate-100">
            {p.upcoming.map((a) => (
              <li key={a.appointment_id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
                <AppointmentSummary appointment={a} />
                {a.can_change && (
                  <div className="flex gap-2">
                    <Button size="sm" variant="secondary" onClick={() => setMoving(a)}>
                      Move
                    </Button>
                    <Button size="sm" variant="ghost" className="text-red-600" onClick={() => setCancelling(a)}>
                      Cancel
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
          <div className="border-t border-slate-100 px-5 py-3 text-sm">
            <Link to={`/staff/appointments`} className="text-brand-600 hover:underline">
              All appointments →
            </Link>
          </div>
        </Card>
      </div>
      <CancelDialog appointment={cancelling} base="/api/staff" onClose={() => setCancelling(null)} />
      <RescheduleDialog appointment={moving} base="/api/staff" onClose={() => setMoving(null)} />
    </>
  );
}
