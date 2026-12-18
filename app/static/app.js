(function () {
  var table = document.getElementById("items");
  if (!table) return;
  var jobId = table.dataset.job;
  var allowHttp = table.dataset.allowHttp === "1";
  var rows = document.getElementById("rows");
  var summary = document.getElementById("summary");
  var downloads = [document.getElementById("zip-link"), document.getElementById("xlsx-link")];
  var STATUS = {wait: "Ожидание", run: "Загрузка…", ok: "Готово", err: "Ошибка", stopped: "Остановлено"};
  var STATE = {queued: "В очереди", running: "Идёт", done: "Завершено", stopped: "Остановлено"};

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }

  function safeUrl(url) {
    if (typeof url !== "string") return false;
    return url.indexOf("https://") === 0 || (allowHttp && url.indexOf("http://") === 0);
  }

  function docsCell(docs, open) {
    var td = el("td");
    if (!docs.length) { td.textContent = "—"; return td; }
    var d = el("details");
    d.open = !!open;
    d.appendChild(el("summary", "Документов: " + docs.length));
    var ul = el("ul");
    docs.forEach(function (doc) {
      var li = el("li");
      var title = doc.title || doc.url;
      if (safeUrl(doc.url)) {
        var a = el("a", title);
        a.href = doc.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        li.appendChild(a);
      } else {
        li.textContent = title;
      }
      if (doc.details) li.appendChild(el("span", " (" + doc.details + ")", "hint"));
      ul.appendChild(li);
    });
    d.appendChild(ul);
    td.appendChild(d);
    return td;
  }

  function render(data) {
    var c = data.job.counts;
    summary.textContent = (STATE[data.job.state] || data.job.state) + ": готово " + c.ok +
      ", ошибок " + c.err + ", ожидает " + (c.wait + c.run) + (c.stopped ? ", остановлено " + c.stopped : "");
    downloads.forEach(function (a) { if (a) a.hidden = !(c.ok > 0); });
    // Раскрытые списки документов сохраняются при перерисовке.
    var opened = {};
    rows.querySelectorAll("details[open]").forEach(function (d) {
      var tr = d.closest("tr");
      if (tr) opened[tr.dataset.sku] = true;
    });
    rows.textContent = "";
    data.items.forEach(function (it) {
      var tr = el("tr", undefined, "st-" + it.status);
      tr.dataset.sku = it.sku;
      tr.appendChild(el("td", it.sku));
      tr.appendChild(el("td", STATUS[it.status] || it.status));
      tr.appendChild(el("td", it.status === "err" ? it.message : (it.name || it.message)));
      tr.appendChild(el("td", it.status === "ok" ? it.photos_loaded + " из " + it.photos_found : "—"));
      tr.appendChild(docsCell(it.docs, opened[it.sku]));
      var td = el("td");
      if (it.pdf) {
        var a = el("a", "Открыть");
        a.href = it.pdf;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        td.appendChild(a);
      } else {
        td.textContent = "—";
      }
      tr.appendChild(td);
      rows.appendChild(tr);
    });
  }

  function poll() {
    fetch("/api/jobs/" + jobId).then(function (r) {
      if (!r.ok) throw new Error(r.status);
      return r.json();
    }).then(function (data) {
      render(data);
      if (data.job.state === "queued" || data.job.state === "running") setTimeout(poll, 2000);
    }).catch(function () {
      summary.textContent = "Не удалось получить данные, повторяю…";
      setTimeout(poll, 5000);
    });
  }
  poll();
})();
