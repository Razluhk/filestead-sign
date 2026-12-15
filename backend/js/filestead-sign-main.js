// Spike C hello page. Replaced by the Vue SPA in phase 1.
(function () {
    function render() {
        var host = document.getElementById("app-content") || document.body;
        var div = document.createElement("div");
        div.style.padding = "2rem";
        var h2 = document.createElement("h2");
        h2.textContent = "Filestead Sign";
        var p = document.createElement("p");
        p.textContent = "Hello from the Filestead Sign ExApp (Spike C). The SPA arrives in Phase 1.";
        div.appendChild(h2);
        div.appendChild(p);
        host.appendChild(div);
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", render);
    } else {
        render();
    }
})();
