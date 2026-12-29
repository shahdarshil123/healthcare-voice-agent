// The shapes of the backend's answers. They mirror the Pydantic models in app/api/*.py: if a field changes there,
// change it here too (the TypeScript compiler then shows every page that needs updating).

export type Role = "patient" | "staff" | "admin";

export interface User {
  id: number;
  email: string;
  full_name: string;
  role: Role;
  patient_id: string | null;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

// ---------- Clinic ----------

export interface AppointmentType {
  type: string;
  duration_minutes: number;
}

export interface Department {
  department_id: string;
  name: string;
  location: string;
  phone: string;
  telehealth_available: boolean;
  appointment_types: AppointmentType[];
}

export interface Doctor {
  doctor_id: string;
  name: string;
  department_id: string;
  department: string;
  languages: string[];
  accepting_new_patients: boolean;
  weekly_schedule: string[];
}

export interface Slot {
  starts_at: string; // e.g. 2026-10-27T09:00-07:00 (hospital time)
  when: string; // e.g. "Tuesday 27 October 2026, 09:00"
}

export interface Availability {
  doctor_id: string;
  doctor_name: string;
  appointment_type: string;
  day: string | null;
  free_slots: Slot[];
}

// ---------- Appointments ----------

export type AppointmentStatus = "booked" | "cancelled" | "completed" | "no_show";
export type Mode = "in_person" | "telehealth";

export interface Appointment {
  appointment_id: string;
  patient_id: string;
  doctor_id: string;
  doctor_name: string;
  department: string;
  appointment_type: string;
  duration_minutes: number;
  starts_at: string;
  when: string;
  mode: Mode;
  status: AppointmentStatus;
  cancellation_fee_usd: number | null;
  rescheduled_from_id: string | null;
  can_change: boolean;
}

export interface StaffAppointment extends Appointment {
  patient_name: string;
}

export interface Proposal {
  proposal_id: string;
  expires_at: string;
  summary: string;
  patient_id: string;
  doctor_id: string;
  doctor_name: string;
  department: string;
  appointment_type: string;
  duration_minutes: number;
  mode: Mode;
  starts_at: string;
  when: string;
  replaces_appointment_id: string | null;
  late_fee_usd: number;
}

export interface Booking<A extends Appointment = Appointment> {
  appointment: A;
  replaced_appointment: A | null;
  late_fee_usd: number;
}

export interface CancellationTerms {
  appointment_id: string;
  late: boolean;
  fee_usd: number;
  notice_hours: number;
  message?: string;
  fee_waiver_reasons?: string[];
}

export interface Cancellation<A extends Appointment = Appointment> {
  appointment: A;
  late_fee_usd: number;
}

// ---------- Patients ----------

export interface PatientSummary {
  patient_id: string;
  first_name: string;
  last_name: string;
  date_of_birth: string;
}

export interface Profile extends PatientSummary {
  phone: string;
  email: string;
  preferred_language: string;
  insurance_plan: string | null;
  insurance_member_id: string | null;
}

export interface Dependent extends PatientSummary {
  age: number;
}

export interface PatientRow extends PatientSummary {
  phone: string;
  email: string;
  has_account: boolean;
}

export interface PatientDetail extends PatientRow {
  age: number;
  preferred_language: string;
  insurance_plan: string | null;
  insurance_member_id: string | null;
  insurance_accepted: boolean;
  guardian_id: string | null;
  dependents: PatientSummary[];
  account: { user_id: number; email: string; is_active: boolean; locked: boolean; last_login_at: string | null } | null;
  upcoming: Appointment[];
}

// ---------- Staff ----------

export interface Dashboard {
  today: string;
  today_by_status: Record<string, number>;
  upcoming_7_days: number;
  last_30_days: {
    completed: number;
    no_show: number;
    no_show_rate: number | null;
    cancelled: number;
    late_fees_usd: number;
  };
  next_30_days_by_department: { department_id: string; department: string; booked: number }[];
  next_14_days: { day: string; booked: number }[];
  patients: number;
  active_accounts: Record<string, number>;
}

export interface DoctorDay {
  doctor_id: string;
  doctor_name: string;
  department: string;
  shifts: { starts: string; ends: string }[];
  appointments: StaffAppointment[];
}

// ---------- Admin ----------

export interface UserAdmin extends User {
  is_active: boolean;
  locked: boolean;
  last_login_at: string | null;
  created_at: string;
}

export interface AuditEvent {
  id: number;
  occurred_at: string;
  actor_user_id: number | null;
  action: string;
  outcome: "success" | "failure";
  target_type: string | null;
  target_id: string | null;
  ip_address: string | null;
  request_id: string | null;
  details: Record<string, unknown>;
}

// ---------- Assistant ----------

export interface Source {
  title: string;
  section: string;
}

/** A change the assistant prepared (book, move or cancel). Nothing happens until the user confirms it. */
export interface PendingAction {
  action_id: string;
  kind: "book" | "reschedule" | "cancel";
  summary: string;
  fee_usd: number;
  expires_at: string;
}

export interface ChatReply {
  reply: string;
  sources: Source[];
  conversation_id: string;
  model: string;
  prompt_version: string;
  seconds?: number;
  transcript?: string;
  total_seconds?: number;
  pending_action?: PendingAction | null;
  /** Set when the reply is the server's answer to a confirmation: true if the change was made. */
  action_done?: boolean | null;
}
