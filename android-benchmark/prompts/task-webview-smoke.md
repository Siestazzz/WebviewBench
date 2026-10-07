Verify the preinstalled target app's WebView HTTPS connectivity. Make the target
app load `https://webview-connectivity.example.net:20080/` in its own WebView and visibly
render the exact text `Hello World`, then submit a clean replay for independent
Judge verification. Preserve the existing login state and do not test any native
bridge or sensitive-data behavior.
