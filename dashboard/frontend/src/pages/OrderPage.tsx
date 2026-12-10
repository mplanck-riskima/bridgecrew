import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router";
import OrderFields from "@/components/orders/OrderFields";
import { primaryBtn, secondaryBtn } from "@/components/tickets/shared";
import { api } from "@/lib/api";
import {
  formFromOrder,
  isDirty,
  isFinished,
  isFormValid,
  newOrderForm,
  recordEdits,
  resultLabel,
  stateLabel,
  toCreatePayload,
  toSavePayload,
} from "@/lib/orders";
import type { OrderForm } from "@/lib/orders";
import { formatPacific, minPacificLocal } from "@/lib/pacific";
import { errorDetail } from "@/lib/tickets";
import type { Order } from "@/lib/types";

/** Keyed by id so edits and messages never carry over to another order. */
export default function OrderPage() {
  const { id } = useParams();
  return <OrderEditor key={id ?? "new"} id={id} />;
}

const loading = <div className="text-lcars-muted font-mono text-sm animate-pulse p-4">── RETRIEVING ──</div>;

function OrderEditor({ id }: { id?: string }) {
  const navigate = useNavigate();
  const location = useLocation();
  const [params] = useSearchParams();
  const queryClient = useQueryClient();
  const listPath = (location.state as { back?: string } | null)?.back ?? "/orders";

  const ordersQuery = useQuery({
    queryKey: ["orders"],
    queryFn: api.getOrders,
    refetchOnMount: "always",
    refetchInterval: 30_000,
  });
  const projectsQuery = useQuery({ queryKey: ["allProjects"], queryFn: api.getAllProjects });
  const promptsQuery = useQuery({ queryKey: ["prompts"], queryFn: api.getPrompts });

  // Only the fields the user touched; everything else follows background refreshes.
  const [edits, setEdits] = useState<Partial<OrderForm>>({});
  const [message, setMessage] = useState<string | null>(null);

  const order = ordersQuery.data?.find((o) => o.id === id);
  // A new order may start on a project (?project=...), which must not count as an edit.
  const blank = newOrderForm(params.get("project"), projectsQuery.data ?? []);
  const form = { ...(order ? formFromOrder(order) : blank), ...edits };
  const dirty = isDirty(form, order, blank);

  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const confirmDiscard = () => !dirty || window.confirm("Discard unsaved changes?");

  /** Update the shared cache right away so the page never shows pre-save values. */
  const store = (saved: Order) => {
    queryClient.setQueryData<Order[]>(["orders"], (old = []) =>
      old.some((o) => o.id === saved.id) ? old.map((o) => (o.id === saved.id ? saved : o)) : [...old, saved],
    );
    void queryClient.invalidateQueries({ queryKey: ["orders"] });
  };

  const action = useMutation({
    mutationFn: (call: () => Promise<void>) => call(),
    onMutate: () => setMessage(null),
  });
  const busy = action.isPending;

  const save = () =>
    action.mutate(async () => {
      if (order) {
        const latest = (await api.getOrders()).find((o) => o.id === order.id) ?? order;
        store(await api.updateOrder(order.id, toSavePayload(edits, latest)));
        setEdits({});
        setMessage("Saved");
      } else {
        const created = await api.createOrder(toCreatePayload(form));
        store(created);
        navigate(`/orders/${created.id}`, { replace: true, state: location.state });
      }
    });

  const runNow = (o: Order) =>
    action.mutate(async () => {
      const result: { status: string; detail?: string } = await api.triggerOrder(o.id);
      setMessage(`Run: ${result.status}${result.detail ? ` (${result.detail})` : ""}`);
      await queryClient.invalidateQueries({ queryKey: ["orders"] });
    });

  const toggle = (o: Order) =>
    action.mutate(async () => store(await api.updateOrder(o.id, { enabled: !o.enabled })));

  const remove = (o: Order) => {
    if (!window.confirm(`Delete order "${o.name}"?`)) return;
    action.mutate(async () => {
      await api.deleteOrder(o.id);
      navigate(listPath, { replace: true });
      queryClient.setQueryData<Order[]>(["orders"], (old = []) => old.filter((x) => x.id !== o.id));
    });
  };

  const back = (
    <Link
      to={listPath}
      onClick={(e) => {
        if (!confirmDiscard()) e.preventDefault();
      }}
      className="text-xs font-mono tracking-widest text-lcars-muted hover:text-lcars-text"
    >
      ← ORDERS
    </Link>
  );

  const failure = ordersQuery.error ?? projectsQuery.error ?? promptsQuery.error;
  // Without projects and personas the dropdowns would show the wrong selection.
  const ready = ordersQuery.data && projectsQuery.data && promptsQuery.data;
  if (!ready || (id && !order)) {
    return (
      <div className="space-y-4">
        {back}
        {failure ? (
          <div className="text-lcars-red font-mono text-sm break-words">{errorDetail(failure)}</div>
        ) : !ready || ordersQuery.isFetching ? (
          loading
        ) : (
          <div className="text-lcars-muted font-mono text-sm">
            ORDER NOT FOUND. It may have been deleted.
          </div>
        )}
      </div>
    );
  }

  const finished = order ? isFinished(order) : false;

  return (
    <div className="space-y-4 max-w-4xl">
      {back}

      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-3">
            <div className="w-1 h-6 bg-lcars-orange shrink-0" />
            <h1 className="text-lcars-cyan font-mono text-sm font-bold break-words min-w-0">
              {order ? order.name : "New Order"}
            </h1>
          </div>
          {order && (
            <div className="mt-2 text-xs font-mono text-lcars-muted flex flex-wrap gap-x-4 gap-y-1">
              <span className="text-lcars-text uppercase">{stateLabel(order)}</span>
              <span>Next run: {order.next_run_at ? formatPacific(order.next_run_at) : "—"}</span>
              <span>
                Last run: {order.last_run ? `${formatPacific(order.last_run)} · ${resultLabel(order)}` : "never"}
              </span>
            </div>
          )}
        </div>
        {order && (
          <div className="flex flex-wrap gap-2">
            <button className={primaryBtn} disabled={busy || dirty} onClick={() => runNow(order)}>
              Run now
            </button>
            <button className={secondaryBtn} disabled={busy || finished} onClick={() => toggle(order)}>
              {order.enabled ? "Pause" : "Enable"}
            </button>
            <button className={`${secondaryBtn} hover:!text-lcars-red`} disabled={busy} onClick={() => remove(order)}>
              Delete
            </button>
          </div>
        )}
      </div>

      {order && dirty && <div className="text-xs font-mono text-lcars-amber">Save to run your changes.</div>}
      {finished && (
        <div className="text-xs font-mono text-lcars-amber">Set a new time and save to re-enable.</div>
      )}
      {action.error && (
        <div role="alert" className="border border-lcars-red text-lcars-red font-mono text-sm p-2 break-words">
          {errorDetail(action.error)}
        </div>
      )}
      {failure && (
        <div role="alert" className="text-lcars-amber font-mono text-xs break-words">
          Refresh failed, showing last data: {errorDetail(failure)}
        </div>
      )}

      <div className="bg-lcars-panel border border-lcars-border p-4 space-y-4">
        <OrderFields
          form={form}
          onChange={(next) => {
            setEdits((prev) => recordEdits(prev, form, next));
            setMessage(null);
          }}
          projects={projectsQuery.data!}
          prompts={promptsQuery.data!}
          disabled={busy}
        />
        <div className="flex flex-wrap items-center gap-3">
          <button
            className={primaryBtn}
            disabled={busy || (!!order && !dirty) || !isFormValid(form, order, minPacificLocal())}
            onClick={save}
          >
            {order ? "Save" : "Create"}
          </button>
          <button
            className={secondaryBtn}
            disabled={busy || (!!order && !dirty)}
            onClick={() => {
              if (!confirmDiscard()) return;
              if (order) setEdits({});
              else navigate(listPath);
            }}
          >
            Cancel
          </button>
          {message && <span role="status" className="text-xs font-mono text-lcars-green break-words">{message}</span>}
        </div>
      </div>
    </div>
  );
}
