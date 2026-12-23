import { describe, expect, it } from "vitest";
import { isCollegeEmail } from "./collegeAccess";

describe("college email validation", () => {
  it.each(["student@itbhu.ac.in", "student@iitbhu.ac.in", "Student@IITBHU.AC.IN"])("accepts %s", (email) => {
    expect(isCollegeEmail(email)).toBe(true);
  });
  it.each(["student@gmail.com", "student@iitbhu.ac.in.example.com", "x@other@itbhu.ac.in", "@iitbhu.ac.in"])("rejects %s", (email) => {
    expect(isCollegeEmail(email)).toBe(false);
  });
});
