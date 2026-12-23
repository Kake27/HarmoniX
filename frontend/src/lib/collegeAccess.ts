export const collegeOnly = import.meta.env.VITE_COLLEGE_ONLY === "true";
export const collegeEmailError = "Use your IIT (BHU) college email (@itbhu.ac.in or @iitbhu.ac.in).";

export function isCollegeEmail(email: string | undefined): boolean {
  return !!email && /^[^@\s]+@(itbhu|iitbhu)\.ac\.in$/i.test(email.trim());
}
