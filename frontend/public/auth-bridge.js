/* global msalRedirectBridge */
"use strict";

(async function completeAuthentication() {
  const status = document.getElementById("auth-status");
  try {
    await msalRedirectBridge.broadcastResponseToMainFrame();
    status.textContent = "Sign-in response delivered. Return to the original gallery window.";
  } catch {
    // Callback URLs and provider error messages may contain authorization data.
    try {
      window.history.replaceState(null, "", window.location.pathname);
    } catch {
      console.error("Could not clear the sign-in response URL. Close this window.");
    }
    console.error("The Microsoft sign-in redirect bridge could not complete.");
    status.setAttribute("role", "alert");
    status.textContent =
      "Sign-in could not finish. Return to the original gallery window and retry. " +
      "If this keeps happening, report the sign-in problem through GitHub Issues without copying this page's URL or any credentials.";
  }
})();
