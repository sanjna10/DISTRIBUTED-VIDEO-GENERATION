import { Suspense } from "react";
import JobView from "@/components/JobView";

export default function JobPage({ params }: PageProps<"/jobs/[id]">) {
  return (
    <Suspense fallback={<p className="text-sm text-muted">Loading job…</p>}>
      {params.then(({ id }) => <JobView jobId={id} />)}
    </Suspense>
  );
}
