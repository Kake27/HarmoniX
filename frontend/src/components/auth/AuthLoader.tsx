import {LoaderCircle} from "lucide-react"; 

export default function AuthLoader() {
    return (
    <main
      className="grid min-h-screen min-h-[100svh] place-items-center bg-[#070b0c]"
      aria-live="polite"
      aria-label="Authenticating"
    >
      <div className="flex -translate-y-px flex-col items-center gap-5">
        <LoaderCircle className="h-12 w-12 animate-spin text-accent" />
        <p className="m-0 font-normal leading-[1.5] tracking-[-0.01em] text-[#e5e9ea] text-[clamp(16px,1.4vw,18px)]">
          Authenticating...
        </p>
      </div>
    </main>
  );
}