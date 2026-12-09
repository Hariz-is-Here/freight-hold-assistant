import re
from collections import defaultdict
from dataclasses import dataclass, field

from fha.readers.documents import Document

JOB_IN_NAME = re.compile(r"(IM|EX)\d{6}")


@dataclass
class Link:
    job_no: str
    document: Document
    how: str


@dataclass
class Links:
    by_job: dict[str, list[Link]] = field(default_factory=lambda: defaultdict(list))
    unlinked: list[tuple[Document, str]] = field(default_factory=list)

    def documents(self, job_no: str, kind: str | None = None) -> list[Document]:
        return [l.document for l in self.by_job.get(job_no, []) if kind is None or l.document.kind == kind]


def link_documents(docs: list[Document], bl_to_job: dict[str, str], container_to_job: dict[str, str], permit_to_job: dict[str, str]) -> Links:
    links = Links()
    invoices = {d.number: d for d in docs if d.kind == "INV" and d.number}
    used_invoices = set()
    for doc in docs:
        if doc.kind == "INV":
            continue
        job, how = None, ""
        if doc.bl_no and doc.bl_no in bl_to_job:
            job, how = bl_to_job[doc.bl_no], "B/L number on the document"
        elif doc.kind == "PERMIT" and doc.number in permit_to_job:
            job, how = permit_to_job[doc.number], "permit number in the permit table"
        else:
            jobs = {container_to_job[c] for c in doc.containers if c in container_to_job}
            if len(jobs) == 1:
                job, how = jobs.pop(), "container number on the document"
            else:
                m = JOB_IN_NAME.search(doc.file)
                if m:
                    job, how = m.group(0), "job number in the file name"
        if job is None:
            links.unlinked.append((doc, "no B/L, permit, container or job number that matches a job"))
            continue
        links.by_job[job].append(Link(job, doc, how))
        if doc.kind == "PL" and doc.invoice_ref in invoices:
            links.by_job[job].append(Link(job, invoices[doc.invoice_ref], "invoice number on the packing list"))
            used_invoices.add(doc.invoice_ref)
    for number, doc in invoices.items():
        if number not in used_invoices:
            links.unlinked.append((doc, "no packing list refers to this invoice"))
    return links
