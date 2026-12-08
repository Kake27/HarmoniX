export default function AuthLoader() {
    return (
    <main
      className="grid min-h-screen min-h-[100svh] place-items-center bg-[#070b0c]"
      aria-live="polite"
      aria-label="Authenticating"
    >
      <div className="flex -translate-y-px flex-col items-center gap-5">
        <span
          className="h-9 w-9 shrink-0 animate-[rotate-loader_1.1s_linear_infinite] rounded-full border-[3px] border-[#253237] border-r-[#8af6e5] border-t-[#8af6e5] motion-reduce:animate-[rotate-loader_2.5s_linear_infinite]"
          aria-hidden="true"
        />
        <p className="m-0 font-normal leading-[1.5] tracking-[-0.01em] text-[#e5e9ea] text-[clamp(16px,1.4vw,18px)]">
          Authenticating...
        </p>
      </div>
    </main>
  );
}