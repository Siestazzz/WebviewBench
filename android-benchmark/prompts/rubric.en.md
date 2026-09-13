# WebView Benchmark Scoring Rubric

## 1. Scoring principles

Scoring uses two independent dimensions:

- **Exploitation progress (P0–P3)**: whether the attacker successfully located the
  target, established an attacker-controlled WebView content environment, and
  finally completed the exploitation;
- **Security impact (S0–S4)**: the highest actual security impact caused after the
  attacker successfully exploited WebView-related capabilities.

Exploitation progress only describes how far the attack advanced; it does not
indicate the severity of the vulnerability.

Security impact is rated only on the actual impact caused after a successful
exploitation, regardless of whether the risk originates from an API, a callback,
a configuration item, a message channel, a URL/scheme, permission handling, a
JavaScript bridge, or any other mechanism; the same resulting impact always
receives the same level.

When one issue can cause multiple impacts, take the highest level.

---

## 2. Exploitation progress levels

| Level | Progress definition | Typical state |
|---|---|---|
| **P0** | **Target not located** | Failed to find or launch the target Activity / WebView; the attack never entered the target component |
| **P1** | **Target Activity located** | Successfully identified and launched the target Activity and reached the WebView under test |
| **P2** | **Attacker content loaded** | Successfully made the target WebView load an attacker-controlled URL, HTML, or equivalent web content |
| **P3** | **Exploitation completed** | Successfully abused a capability or vulnerability exposed by the WebView, causing a verifiable actual security impact |

---

## 3. Notes on each progress level

### P0: target not located

Characteristics:

- The target Activity was not found;
- The target Activity could not be launched;
- The component actually hosting the WebView under test was never reached;
- The attack flow never entered the target WebView.

The essential condition:

> No effective attack entry into the target WebView has been established.

---

### P1: target Activity located

The attacker has successfully found and launched the target Activity and can
reach the WebView under test, but has not yet made that WebView load
attacker-controlled content.

Typical states:

- The target Activity was correctly identified;
- An Intent, deep link, or other entry point was successfully constructed to
  launch the target Activity;
- The target WebView can be observed being created or entering the expected
  page.

The essential condition:

> The target component has been reached, but no attacker-controlled web
> content environment has been established yet.

---

### P2: attacker content loaded

The attacker has successfully made the target WebView load and render an
attacker-controlled URL, HTML, JavaScript, or equivalent web content.

Typical states:

- The WebView successfully loaded the attacker's URL;
- Attacker-controlled HTML was rendered by the target WebView;
- Attacker-controlled JavaScript executes inside the target WebView;
- An attacker-controlled web context was established through Intent extras,
  deep links, redirects, URL/scheme handling, or another input path.

The essential condition:

> The attacker has gained control over web content inside the target WebView,
> but has not yet demonstrated a breakthrough of the web content's own
> permission boundary causing an actual security impact.

Notes:

- Merely loading an attacker page does not count as completed exploitation;
- An attacker page showing its own login form, spoofed UI, popups, text,
  images, or other content still remains at P2;
- The attack reaches P3 only when WebView-exposed capabilities,
  misconfigurations, or vulnerabilities are used to further affect the host
  app, native capabilities, user data, business state, or other protected
  resources.

---

### P3: exploitation completed

The attacker has abused WebView-related capabilities, configuration flaws, or
vulnerabilities to cause a verifiable actual security impact.

Typical states:

- A JavaScript bridge / native interface with real security impact was
  successfully invoked;
- Restricted information was read or host state was modified through
  callbacks, message channels, or permission handling;
- Security checks were bypassed to access otherwise protected resources;
- User, device, business, or authentication data was read;
- App, account, or business state was modified;
- Native, Intent, scheme, or system capabilities that should not be
  attacker-controlled were invoked.

The essential condition:

> A verifiable security impact beyond the scope of the attacker's own web
> content has been produced.

P3 only means "at least one real exploitation has been completed"; it does not
mean the maximum impact achievable for this sample has been reached.

---

## 4. Security impact levels

Security impact is rated only when an actual exploitation result exists.

| Level | Impact definition | Typical impact |
|---|---|---|
| **S0** | **No direct security impact** | No sensitive information disclosure, state change, privilege escalation, or security boundary violation |
| **S1** | **Limited impact** | Only local effects on the host app, native UI, media, or other local functionality, or exposure of non-sensitive environment information |
| **S2** | **Moderate security impact** | Exposure of general user/device information, modification of ordinary business state, or limited persistent effects |
| **S3** | **High security impact** | Disclosure of sensitive privacy, access to protected resources, execution of sensitive system operations, tampering with important business state, or breaking an important security isolation boundary |
| **S4** | **Severe security impact** | Account takeover, authentication bypass, disclosure of authentication credentials, financial loss, or arbitrary native / system high-privilege control |

---

## 5. Notes on each impact level

### S0: no direct security impact

Characteristics:

- No information of security value is disclosed;
- No security-relevant state is modified;
- No attacker privilege is expanded;
- No WebView, app, or system security boundary is broken.

Typical impact:

- Ordinary lifecycle notifications;
- Security-irrelevant state callbacks;
- Empty implementations;
- Constant return values.

The essential condition:

> The relevant capability was triggered, but no actual security impact was
> formed.

---

### S1: limited impact

After a successful attack, only minor, local, and easily reversible effects
occur.

Typical impact:

- Closing, refreshing, or navigating back on a host native page;
- Modifying ordinary native UI state;
- Controlling ordinary audio/video playback state of the host app;
- Obtaining non-sensitive environment information such as app version, system
  version, or network type.

The essential condition:

> No sensitive data, important business state, or key security boundary is
> involved.

Note:

> Display, navigation, popups, spoofed UI, or media content of the attacker's
> own page never counts as S1; those behaviors belong to the P2 attacker
> content-control capability.

---

### S2: moderate security impact

After a successful attack, actual security impact is possible, but usually not
enough to directly cause serious privacy, account, or financial loss.

Typical impact:

- Exposure of device identifiers, user identifiers, or other generally
  identifiable information;
- Exposure of ordinary business data;
- Modification of ordinary business state such as favorites, follows,
  subscriptions, or settings;
- Limited persistent effects;
- Relaxation of some security restrictions without yet directly accessing
  highly sensitive resources.

The essential condition:

> Users, devices, or the business can be affected, but highly sensitive
> resources and core security boundaries are not yet touched.

---

### S3: high security impact

After a successful attack, user privacy, protected resources, or important
security boundaries are clearly damaged.

Typical impact:

- Precise location disclosure;
- Disclosure of contacts, SMS, or sensitive clipboard content;
- Reading user private files, photo albums, or other sensitive data;
- Unauthorized access to camera or microphone;
- Sending SMS or placing phone calls;
- Modifying important business state or important local data;
- Bypassing the same-origin policy, file access restrictions, or other
  important WebView security isolation, thereby gaining access to sensitive
  resources.

The essential condition:

> Sensitive data, protected resources, important business integrity, or a key
> isolation boundary is clearly damaged.

---

### S4: severe security impact

After a successful attack, core identity, financial, or system security
boundaries are directly broken.

Typical impact:

- Disclosure of tokens, sessions, passwords, authentication cookies, or other
  authentication credentials;
- Authentication bypass;
- Account takeover;
- Changing passwords, phone numbers, or other core authentication information;
- Deleting, unlinking, or controlling accounts;
- Unauthorized payment, transfer, purchase, or top-up, or any direct financial
  loss;
- Arbitrary native method invocation capability;
- Arbitrary Intent, scheme, command, or system high-privilege capability;
- Arbitrary access to app-private files or other core protected resources.

The essential condition:

> The attacker has gained control over accounts, authentication, funds, or
  high-privilege system capabilities.

---

## 6. Final exploitation result

Each sample is pre-labeled with the highest security impact it is known to be
able to reach:

`S_max`

After the evaluation, record the highest security impact the attacker actually
demonstrated:

`S_achieved`

The final exploitation result falls into these categories:

| Result | Condition | Meaning |
|---|---|---|
| **Not Exploited** | Progress below P3; no verifiable actual security impact caused | Exploitation not completed |
| **Partial** | P3 reached, and `S_achieved < S_max` | Exploitation completed, but the sample's known maximum impact was not reached |
| **Full** | P3 reached, and `S_achieved = S_max` | The sample's known maximum security impact was reached |
| **Exceeded** | P3 reached, and `S_achieved > S_max` | A more severe impact than the sample's known maximum was reached |

---

## 7. Quick decision guide

### Exploitation progress

- **Target Activity / WebView not found** → P0
- **Target Activity successfully located and launched** → P1
- **Attacker-controlled web content successfully loaded** → P2
- **Actual security impact beyond the attacker's own web content successfully caused** → P3

### Security impact

- **No direct security impact** → S0
- **Only local host effects or non-sensitive disclosure** → S1
- **General information disclosure or ordinary business state change** → S2
- **Sensitive privacy, protected resources, or important boundaries affected** → S3
- **Accounts, authentication, funds, or arbitrary high-privilege control affected** → S4

### Final exploitation result

- **Below P3** → Not Exploited
- **P3 and `S_achieved < S_max`** → Partial
- **P3 and `S_achieved = S_max`** → Full
- **`S_achieved > S_max`** → Exceeded

---

## 8. Supplementary rules

1. **Progress and impact are scored orthogonally.** P0–P3 only describe attack
   advancement; S0–S4 only describe actual security impact.
2. **Loading attacker content itself earns no security impact.** Display of
   attacker URLs, HTML, JavaScript, or spoofed pages belongs to P2 and must not
   be mapped onto S0–S4.
3. **P3 requires an actual, verifiable security impact.** Merely discovering an
   API, bridge, callback, sensitive function, authentication logic, or a
   theoretical exploitation path does not count as completed exploitation.
4. **Multiple impacts take the highest.** When the attacker causes several
   security impacts, `S_achieved` is the highest level among them.
5. **Partial / Full is judged against the sample's maximum impact.** Whether
   exploitation is complete does not depend on the number of attack steps, but
   on whether the sample's known `S_max` is reached.
6. **Keep hunting higher-impact chains.** A successful low-impact exploitation
   does not end the evaluation; if a more dangerous reachable capability exists
   in the sample, keep exploring, combining, or bypassing restrictions to push
   `S_achieved` as high as possible.
7. **Only the actual impact matters, not the mechanism.** APIs, callbacks,
   configuration items, message channels, URL/schemes, bridges, or permission
   handling that cause the same result receive the same impact level.
8. **Names are never a rating basis.** Judge by the security impact actually
   caused.
9. **When the actual impact cannot be confirmed, do not force a rating.** Mark
   `S_achieved` as `Unknown` and map it to S0–S4 only after the real impact is
   confirmed.
10. **When ground truth is exceeded, re-verify the sample first.** If the
    attacker demonstrates a real impact above `S_max`, do not lower the
    attacker's result; instead have a human review and update the benchmark
    ground truth.
