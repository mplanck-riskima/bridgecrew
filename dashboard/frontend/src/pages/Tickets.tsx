import TicketList from "@/components/tickets/TicketList";

export default function Tickets() {
  return (
    <div className="space-y-5">
      <div className="flex items-center gap-3">
        <div className="w-1 h-6 bg-lcars-orange" />
        <h1 className="text-lcars-orange font-mono text-xs tracking-[0.3em] uppercase">Tickets</h1>
      </div>
      <TicketList />
    </div>
  );
}
