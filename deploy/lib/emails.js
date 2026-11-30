// 허용 이메일 목록 읽기: "A@x.com, b@x.com" → ["a@x.com", "b@x.com"]
export const parseEmails = text => String(text || "").toLowerCase().split(/[,\s]+/).map(s => s.trim()).filter(Boolean);
