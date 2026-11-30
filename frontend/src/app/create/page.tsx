import type { Metadata } from "next";
import { notFound } from "next/navigation";
import CreateClient from "./CreateClient";

const AUTHORING_ENABLED = process.env.NEXT_PUBLIC_AUTHORING_ENABLED === "1";

export const metadata: Metadata = {
  title: AUTHORING_ENABLED ? "Create a demo" : "Not found",
  robots: { index: false, follow: false },
};

export default function CreatePage() {
  if (!AUTHORING_ENABLED) notFound();
  return <CreateClient />;
}