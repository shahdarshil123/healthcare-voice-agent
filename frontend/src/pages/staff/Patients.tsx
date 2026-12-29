import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Card, Empty, ErrorMessage, Input, Pager, PageHeader, Spinner, Table, Td } from "@/components/ui";
import { api } from "@/lib/api";
import type { Page, PatientRow } from "@/lib/types";

const LIMIT = 25;

/** Waits until typing pauses, so we don't send a search for every key press. */
export function useDebounced<T>(value: T, ms = 300): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

export function PatientsPage() {
  const [text, setText] = useState("");
  const [offset, setOffset] = useState(0);
  const q = useDebounced(text.trim());
  const patients = useQuery({
    queryKey: ["patients", q, offset],
    queryFn: () => api.get<Page<PatientRow>>("/api/staff/patients", { q, limit: LIMIT, offset }),
  });

  return (
    <>
      <PageHeader title="Patients" />
      <div className="relative mb-4 max-w-md">
        <Search className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-slate-400" aria-hidden />
        <Input
          className="pl-9"
          placeholder="Search by name, patient ID or date of birth (YYYY-MM-DD)"
          aria-label="Search patients"
          value={text}
          onChange={(e) => (setText(e.target.value), setOffset(0))}
        />
      </div>
      <Card>
        {patients.isLoading && <Spinner />}
        <ErrorMessage error={patients.error} />
        {patients.data?.items.length === 0 && <Empty>No patient matches.</Empty>}
        {patients.data && patients.data.items.length > 0 && (
          <Table head={["Patient", "Born", "Phone", "Email", "Account"]}>
            {patients.data.items.map((p) => (
              <tr key={p.patient_id}>
                <Td>
                  <Link to={`/staff/patients/${p.patient_id}`} className="font-medium text-brand-600 hover:underline">
                    {p.last_name}, {p.first_name}
                  </Link>
                  <p className="text-xs text-slate-400">{p.patient_id}</p>
                </Td>
                <Td>{p.date_of_birth}</Td>
                <Td>{p.phone}</Td>
                <Td>{p.email}</Td>
                <Td>{p.has_account ? <Badge tone="green">Yes</Badge> : <Badge>No</Badge>}</Td>
              </tr>
            ))}
          </Table>
        )}
        {patients.data && <Pager {...patients.data} onChange={setOffset} />}
      </Card>
    </>
  );
}
