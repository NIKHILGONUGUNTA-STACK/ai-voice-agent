const STEPS = [
  "REQUESTED",
  "IDENTIFIED",
  "AUTHENTICATED",
  "AWAITING_CONFIRMATION",
  "EXECUTED",
];

interface Props {
  workflowState: string;
  authState: string;
}

export function WorkflowStepper({ workflowState, authState }: Props) {
  const effectiveIndex = (() => {
    if (workflowState === "EXECUTED") return 4;
    if (workflowState === "AWAITING_CONFIRMATION") return 3;
    if (authState === "AUTHENTICATED") return 2;
    if (authState === "IDENTIFIED") return 1;
    if (workflowState === "REQUESTED") return 0;
    return -1;
  })();

  const isFailed = workflowState === "FAILED" || workflowState === "REJECTED";

  return (
    <div className="stepper" aria-label="Workflow progress">
      {STEPS.map((step, idx) => {
        let cls = "step-item";
        if (isFailed && idx === Math.max(0, effectiveIndex)) cls += " step-failed";
        else if (idx < effectiveIndex) cls += " step-done";
        else if (idx === effectiveIndex) cls += " step-current";
        return (
          <div key={step} className={cls}>
            <span className="step-dot" />
            <span className="step-label">{step.replace("_", " ")}</span>
          </div>
        );
      })}
    </div>
  );
}
