import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { AppointmentSummary } from "@/components/appointments";
import { BookingWizard } from "@/components/BookingWizard";
import { Alert, Button, Card, PageHeader, Spinner } from "@/components/ui";
import { api } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import type { Booking, Dependent } from "@/lib/types";

export function BookPage() {
  const { user } = useAuth();
  const [booked, setBooked] = useState<Booking | null>(null);
  const [round, setRound] = useState(0); // a new number starts a fresh wizard
  const dependents = useQuery({ queryKey: ["dependents"], queryFn: () => api.get<Dependent[]>("/api/me/dependents") });

  if (dependents.isLoading) return <Spinner />;
  const choices = [
    { patient_id: user!.patient_id!, name: `Me (${user!.full_name})` },
    ...(dependents.data ?? []).map((d) => ({ patient_id: d.patient_id, name: `${d.first_name} ${d.last_name} (age ${d.age})` })),
  ];

  return (
    <>
      <PageHeader title="Book a visit" />
      {booked ? (
        <Card className="space-y-4 p-5">
          <Alert tone="green">Booked. We look forward to seeing you.</Alert>
          <AppointmentSummary appointment={booked.appointment} />
          <div className="flex gap-2">
            <Link to="/portal">
              <Button>See my appointments</Button>
            </Link>
            <Button variant="secondary" onClick={() => (setBooked(null), setRound(round + 1))}>
              Book another
            </Button>
          </div>
        </Card>
      ) : (
        <BookingWizard key={round} base="/api/me" patientChoices={choices} onBooked={setBooked} />
      )}
    </>
  );
}
