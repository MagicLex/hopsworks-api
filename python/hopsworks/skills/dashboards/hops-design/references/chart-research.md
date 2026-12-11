# Chart research

Part of **hops-design**: the research each chart rule in its "Charts" section rests on.

- Position on a common scale is read most accurately, then length, then angle and area
  (Cleveland and McGill, *Graphical Perception*, JASA 79(387), 1984; replicated by Heer and
  Bostock, *Crowdsourcing Graphical Perception*, CHI 2010). Pie and donut slices are read from
  arc, angle and area, all less accurate than a shared baseline (Skau and Kosara, *Arcs,
  Angles, or Areas*, Computer Graphics Forum 35(3), EuroVis 2016). This guides the choice of
  form; it bans none.
- A title that states the finding is what readers recall, and it frames how they read the
  chart (Kong, Liu, Karahalios, *Frames and Slants in Titles of Visualizations on
  Controversial Topics*, CHI 2018; Borkin et al., *Beyond Memorability*, IEEE TVCG 2015).
  Readers prefer charts with text annotations and take away what the annotation says
  (Stokes, Setlur, Cogley, Satyanarayan, Hearst, *Striking a Balance*, IEEE TVCG 29(1), 2023).
  The annotated chart is the base genre of narrative visualisation (Segel and Heer,
  *Narrative Visualization*, IEEE TVCG 16(6), 2010).
- Colour carries meaning only when it is scarce: grey for context, one saturated hue for the
  focus (Few, *Practical Rules for Using Color in Charts*, Visual Business Intelligence
  Newsletter, 2008). Small marks need larger colour differences than large ones (Szafir,
  *Modeling Color Difference for Visualization Design*, IEEE TVCG 24(1), 2018). Palettes are
  checked under simulated colour vision deficiency (Machado, Oliveira, Fernandes, IEEE TVCG
  15(6), 2009). Mark contrast: WCAG 2.2, SC 1.4.11; identity not by colour alone: SC 1.4.1.
- A truncated value axis inflates the perceived effect, even when the truncation is marked
  (Correll, Bertini, Franconeri, *Truncating the Y-Axis: Threat or Menace?*, CHI 2020).
- On phones, linear layouts are read faster than radial ones (Brehmer, Lee, Isenberg, Choe,
  *Visualizing Ranges over Time on Mobile Phones*, IEEE TVCG 26(1), 2019). A small version
  keeps the message and drops density (Kim, Moritz, Hullman, *Design Patterns and Trade-Offs
  in Responsive Visualization for Communication*, Computer Graphics Forum 40(3), 2021;
  Hoffswell, Li, Liu, *Techniques for Flexible Responsive Visualization Design*, CHI 2020).
- Gridlines and frames are ink that carries no data: keep them light (Tufte, *The Visual
  Display of Quantitative Information*, data-ink ratio). Every chart's numbers in a table:
  WCAG 2.2, SC 1.1.1. A fixed chart height keeps the page still (web.dev, Cumulative Layout
  Shift).
- Rated beauty raises trust in a chart (Lin and Thornton, *Fooled by beautiful data*,
  PsyArXiv preprint, 2021, DOI 10.31234/osf.io/dnr9s) and perceived aesthetics go with longer
  engagement (Cawthon and Vande Moere, *The Effect of Aesthetic on the Usability of Data
  Visualization*, IEEE IV 2007). Both are correlational or preprint results: they support
  care in the details, not any number on a page.
- Practice: the Urban Institute *Data Visualization Style Guide* (left-aligned titles,
  sentence case, bars from zero, a source line on every figure); the Financial Times *Visual
  Vocabulary* (form chosen by the relationship shown); Datawrapper, Muth, *What to consider
  when using text in data visualizations*, 2022 (label directly, two text sizes).
