Domain: Plant physiology.

Data file: Phot-7shoX5.xlsx.

In the data file, column I contains Q, and column WPD contains VPD.
The names of all other variables correspond to their respective column names.

When constructing cross-validation sets, use groups of records corresponding
to individual days as the cross-validation units. The day number is stored
in the Dat field.

The objective is to develop a model describing the dynamics of the water
content W (kg) in a tree.

Water loss is governed by transpiration:

E(t) = Eq(Q(t)) * Evpd(VPD(t)) * G(W(t)),

where:
    Q   - solar radiation;
    VPD - atmospheric vapor pressure deficit;
    W   - water content of the tree.

Here, G(W) is a stomatal regulation function depending on the water content.
This function is monotonically non-decreasing.

Water uptake from the soil is governed by a non-negative, monotonically
non-increasing function WFlow(W(t)).

Units of measurement:
    E   - mmol H₂O m⁻² s⁻¹
    VPD - Pa
    Q   - µmol photons m⁻² s⁻¹
    W   - kg

Model parameters:
    Sneedles = 32 / 2 (m²)  - Effective needle surface area of the tree
    Wmin     = 68.0 (kg)    - Minimum water content of the tree
    Wmax     = 75.0 (kg)    - Maximum water content of the tree
    Dt       = 0.5 (h)      - Model time step
