import { useEffect } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  Compass,
  X,
  ChevronLeft,
} from "lucide-react";
import { useWorkbench } from "../../context/WorkbenchContext";

interface TourStepSpec {
  step: number;
  title: string;
  body: string;
  ctaLabel: string;
  targetRoute: string;
}

const TOUR_STEPS: TourStepSpec[] = [
  {
    step: 1,
    title: "Live Privacy-Blind Trace (Zero Raw KYC)",
    body: "You're looking at a live 4-hop mule ring traced across BANK_A → BANK_B → BANK_C in milliseconds. Accounts stay HMAC-hashed, supernodes are pruned, and check the right panel for the hidden K1 sibling accomplice.",
    ctaLabel: "Next: Provenance vs. Legacy",
    targetRoute: "/investigation?case=CASE-2041&tour=2",
  },
  {
    step: 2,
    title: "Provenance Mode vs. Legacy Clearing Hub",
    body: "Click the highlighted PROVENANCE MODE pill in the top bar. In Provenance mode, each UTR carries an AES-256-GCM origin envelope. Legacy clearing hubs strip that metadata so origin branches can't be recovered.",
    ctaLabel: "Next: 2-of-3 Break-Glass",
    targetRoute: "/investigation?case=CASE-2041&tour=3",
  },
  {
    step: 3,
    title: "Trigger 2-of-3 Multi-Party Break-Glass Unmasking",
    body: "Look at the highlighted Break-Glass panel on the right. Try selecting only 1 keyholder to see the cryptographic rejection — then select 2 of 3 (e.g. Bank Fraud Officer + RBI Regulator) and click Execute Break-Glass to decrypt BANKA-BR042 live.",
    ctaLabel: "Next: Verify SHA-256 Audit",
    targetRoute: "/audit?tour=4",
  },
  {
    step: 4,
    title: "Verify the Tamper-Evident SHA-256 Audit Chain",
    body: "Every mode switch and break-glass decryption is recorded below in an append-only SHA-256 hash chain. Click Verify Chain to validate every link or export a compliance-ready FIU-IND STR JSON bundle.",
    ctaLabel: "Explore Command Center",
    targetRoute: "/app",
  },
];

export function GuidedTourBanner() {
  const { tourStep, setTourStep, endTour } = useWorkbench();
  const [searchParams, setSearchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();

  // Activate or sync tour step only when ?tour=1..4 changes in the URL
  const tourParam = searchParams.get("tour");
  useEffect(() => {
    if (!tourParam) return;
    const parsed = Number(tourParam);
    if (parsed >= 1 && parsed <= 4) {
      setTourStep(parsed);
    }
  }, [tourParam, setTourStep]);

  if (tourStep === null) return null;

  const spec = TOUR_STEPS[tourStep - 1] ?? TOUR_STEPS[0];

  function goToStep(next: number) {
    if (next > TOUR_STEPS.length) {
      endTour();
      navigate("/app");
      return;
    }
    const nextSpec = TOUR_STEPS[next - 1];
    setTourStep(next);
    if (next === 4) {
      navigate("/audit?tour=4");
    } else if (!location.pathname.startsWith("/investigation")) {
      navigate(`/investigation?case=CASE-2041&tour=${next}`);
    } else {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.set("tour", String(next));
      setSearchParams(nextParams, { replace: true });
    }
    void nextSpec;
  }

  function handleDismiss() {
    endTour();
    if (searchParams.has("tour")) {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.delete("tour");
      setSearchParams(nextParams, { replace: true });
    }
  }

  return (
    <div className="bg-[#0F1422] text-white border-b border-indigo-500/30 px-5 sm:px-6 py-3 no-print">
      <div className="max-w-[1440px] mx-auto flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="flex items-start gap-3 min-w-0">
          <div className="mt-0.5 h-7 w-7 rounded-lg bg-[#5B4FE9] flex items-center justify-center shrink-0">
            <Compass className="h-4 w-4 text-white" />
          </div>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[11px] font-bold uppercase tracking-wider text-indigo-300 font-mono-tabular">
                Interactive Tour · Step {spec.step} of {TOUR_STEPS.length}
              </span>
              <div className="flex items-center gap-1">
                {TOUR_STEPS.map((s) => (
                  <button
                    key={s.step}
                    type="button"
                    onClick={() => goToStep(s.step)}
                    aria-label={`Go to tour step ${s.step}`}
                    className={`h-1.5 rounded-full transition-all ${
                      s.step === spec.step
                        ? "w-5 bg-[#5B4FE9]"
                        : s.step < spec.step
                        ? "w-2 bg-emerald-400"
                        : "w-2 bg-white/20 hover:bg-white/40"
                    }`}
                  />
                ))}
              </div>
            </div>
            <div className="mt-0.5 text-[13.5px] font-semibold text-white">
              {spec.title}
            </div>
            <p className="mt-0.5 text-[12.5px] text-slate-300 leading-relaxed max-w-3xl">
              {spec.body}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-2 shrink-0 self-end lg:self-center">
          {spec.step > 1 && (
            <button
              type="button"
              onClick={() => goToStep(spec.step - 1)}
              className="inline-flex items-center gap-1 rounded-lg border border-white/15 bg-white/5 hover:bg-white/10 px-2.5 py-1.5 text-[12px] font-medium text-slate-200 transition"
            >
              <ChevronLeft className="h-3.5 w-3.5" />
              Back
            </button>
          )}
          <button
            type="button"
            onClick={() => goToStep(spec.step + 1)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#5B4FE9] hover:bg-[#4F46E5] px-3.5 py-1.5 text-[12px] font-semibold text-white shadow-xs transition whitespace-nowrap"
          >
            {spec.step === TOUR_STEPS.length ? (
              <>
                <CheckCircle2 className="h-3.5 w-3.5" />
                {spec.ctaLabel}
              </>
            ) : (
              <>
                {spec.ctaLabel}
                <ArrowRight className="h-3.5 w-3.5" />
              </>
            )}
          </button>
          <button
            type="button"
            onClick={handleDismiss}
            title="Dismiss guided tour"
            className="rounded-lg p-1.5 text-slate-400 hover:bg-white/10 hover:text-white transition"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>
    </div>
  );
}
