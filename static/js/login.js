/* Login success animation.
   These forms are still plain server-rendered POSTs (this app has no SPA
   layer) - to show the unlock animation only on a CONFIRMED success (never
   on a wrong password/OTP), the "final" forms are intercepted with fetch()
   instead of letting the browser submit them directly:
     - fetch follows the POST's redirect automatically
     - response.redirected === true means the server sent a 302 (i.e. login
       succeeded and moved you off the login page) - only then do we play
       the animation, then navigate to response.url ourselves once it ends
     - if the server just re-rendered the login page with an error instead
       (no redirect), we swap the document to that response's HTML directly -
       same visual result as a normal failed-login page reload, just
       arrived at via fetch instead of a native form submission
   The "request OTP" and "change number" forms are deliberately NOT
   intercepted (no .js-secure-submit class) - they're intermediate steps,
   not an access-granted moment, so they submit normally. */
(function () {
  const forms = document.querySelectorAll("form.js-secure-submit");
  const overlay = document.getElementById("unlockOverlay");
  if (!forms.length || !overlay) return;

  forms.forEach((form) => {
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      if (btn) { btn.disabled = true; btn.textContent = "Verifying…"; }

      let response;
      try {
        response = await fetch(form.action || window.location.href, {
          method: "POST",
          body: new FormData(form),
        });
      } catch (err) {
        // Network/Ollama-unrelated failure (e.g. server down) - fall back
        // to a real form submission so the person isn't stuck on a dead
        // button. Calling the DOM .submit() method (not a synthetic
        // 'submit' event) bypasses this same listener, so it can't loop.
        form.submit();
        return;
      }

      // response.redirected alone isn't a safe enough signal - the
      // customer OTP-verify route also issues a redirect back to the
      // LOGIN page itself if the OTP session has expired (e.g. stale
      // form after a long pause), which is not success. Only treat it as
      // success if the final URL has actually left the login pages.
      const succeeded = response.redirected && !/\/login\//.test(response.url);

      if (succeeded) {
        playUnlockAnimation(() => {
          window.location.href = response.url;
        });
      } else if (response.redirected) {
        // Redirected, but back to a login page (e.g. expired OTP
        // session) - just go there directly, no animation.
        window.location.href = response.url;
      } else {
        const html = await response.text();
        document.open();
        document.write(html);
        document.close();
      }
    });
  });

  function playUnlockAnimation(onDone) {
    overlay.classList.add("active");
    // Timing matches the CSS: shackle swings open (0-500ms), checkmark
    // draws in (450-950ms), brief hold, then navigate. Kept short enough
    // to feel responsive rather than making someone wait on a login.
    setTimeout(onDone, 1400);
  }
})();
