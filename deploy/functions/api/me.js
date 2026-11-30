// 지금 로그인한 사람(화면 위쪽에 이메일을 보여 줄 때 쓴다)
export async function onRequestGet({ data }) {
  return new Response(JSON.stringify({ email: data.email }), { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" } });
}
