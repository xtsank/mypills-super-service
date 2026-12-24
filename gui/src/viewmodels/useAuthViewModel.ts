import { useEffect, useState } from "react";
import { authSettings, changePassword, login, normalizeError, recoverPassword, register, verifyCode } from "../api/client";
import type { AuthResDto } from "../api/types";
import { useAuth } from "../store/authStore";

export function useAuthViewModel() {
  const auth = useAuth();
  const [loginValue, setLoginValue] = useState("");
  const [password, setPassword] = useState("");
  const [email, setEmail] = useState("");
  const [age, setAge] = useState(30);
  const [weight, setWeight] = useState(70);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  const [lab5, setLab5] = useState(false);
  const [stage, setStage] = useState<"credentials" | "code" | "password">("credentials");
  const [challenge, setChallenge] = useState("");
  const [code, setCode] = useState("");
  const [newPassword, setNewPassword] = useState("");
  useEffect(() => { void authSettings().then(s => setLab5(s.email_2fa)).catch(() => {}); }, []);

  function accept(result: AuthResDto) {
    setPassword("");
    if (result.token && result.user) {
      auth.setAuth(result.token, result.user);
    } else if (result.next === "login_required") {
      setStage("credentials");
      setMessage("Аккаунт создан. Войдите с логином и паролем.");
    } else if (result.challenge_id) {
      setChallenge(result.challenge_id);
      setCode("");
      setStage(result.next === "password_change_required" ? "password" : "code");
      setMessage(result.next === "password_change_required"
        ? "Установите новый пароль, затем войдите заново."
        : "Введите код из письма. Он действует 5 минут.");
    }
  }
  async function perform(action: () => Promise<void>) {
    setLoading(true);
    setMessage("");
    try { await action(); } catch (error) { setMessage(normalizeError(error).message); }
    finally { setLoading(false); }
  }
  async function submit(mode: "login" | "register") {
    await perform(async () => {
      if (stage === "code") { accept(await verifyCode(challenge, code)); return; }
      if (stage === "password") {
        await changePassword(challenge, newPassword);
        setNewPassword(""); setStage("credentials"); setChallenge("");
        setMessage("Пароль обновлён. Войдите с новым паролем.");
        return;
      }
      accept(mode === "login" ? await login({login: loginValue, password})
        : await register({login: loginValue, password, email, age, weight}));
    });
  }
  async function recover() {
    await perform(async () => { accept(await recoverPassword(loginValue)); });
  }
  function reset() {
    setStage("credentials"); setChallenge(""); setCode(""); setPassword(""); setNewPassword(""); setMessage("");
  }
  return { loginValue, setLoginValue, password, setPassword, email, setEmail,
    age, setAge, weight, setWeight, loading, message, submit, lab5, stage,
    code, setCode, newPassword, setNewPassword, recover, reset };
}
