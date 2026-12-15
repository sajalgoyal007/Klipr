import { Dashboard } from "@/components/dashboard";
import { getSnapshot } from "@/lib/data";

export const dynamic = "force-dynamic";

export default async function HomePage() {
  const snapshot = await getSnapshot();
  return <Dashboard initial={snapshot} />;
}
