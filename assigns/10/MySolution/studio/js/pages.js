// The sign-in portal (/) and the /register page: their forms, connected to the
// authentication adapter (auth.js). No URL of the API and no detail of the
// CSRF token or the session appears here.

import { createAuth } from "./auth.js";
import {
  clearFormError, describeAuthError, showFormError, whileBusy, wireLengthCounter, wireShowPassword,
} from "./forms.js";

const $ = (id) => document.getElementById(id);
const auth = createAuth((...args) => fetch(...args));

function setUpSignIn() {
  const form = $("signin-form");
  wireShowPassword($("signin-show"), $("signin-password"));

  // Someone who is already signed in is told so; they may still sign in as another account.
  auth.start().then((account) => {
    if (account === null) return;
    $("signin-already-text").textContent = `You are signed in as ${account.username}.`;
    $("signin-already").hidden = false;
  }).catch(() => { /* the form below reports the problem when it is used */ });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearFormError($("signin-error"));
    try {
      await whileBusy(form, () => auth.signIn($("signin-username").value, $("signin-password").value));
      window.location.assign("/workspace");
    } catch (error) {
      showFormError($("signin-error"), describeAuthError(error));
    }
  });
}

function setUpRegister() {
  const form = $("register-form");
  wireShowPassword($("register-show"), $("register-password"), $("register-confirm"));
  const updateCount = wireLengthCounter($("register-password"), $("register-count"));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    clearFormError($("register-error"));
    $("register-done").hidden = true;
    const password = $("register-password").value;
    if (password.normalize("NFC") !== $("register-confirm").value.normalize("NFC")) {
      showFormError($("register-error"), "The two passwords are not the same. Type the same password in both boxes.");
      return;
    }
    try {
      const acknowledgement = await whileBusy(form, () => auth.register($("register-username").value, password));
      $("register-done-text").textContent = acknowledgement;
      $("register-done").hidden = false;
      $("register-password").value = "";
      $("register-confirm").value = "";
      updateCount();
    } catch (error) {
      showFormError($("register-error"), describeAuthError(error));
    }
  });
}

if ($("signin-form")) setUpSignIn();
if ($("register-form")) setUpRegister();
