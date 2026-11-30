!!****if* source/physics/Eos/EosMain/Tabulated/eos_tabReadSesameTables
!!
!! NAME
!!
!!  eos_tabReadSesameTables
!!
!! SYNOPSIS
!!
!!  call eos_tabReadSesameTables (character     (in) :: tableName (len=80),
!!						   	        logical     (in) :: wanted,
!!          	       eosT_tableGroupDescT  (inout) :: td,
!!                       eosT_oneVarTablePT  pointer :: tbZF,
!!                       eosT_oneVarTablePT  pointer :: tbEN,
!!                       eosT_oneVarTablePT  pointer :: tbPR,
!!                       eosT_oneVarTablePT  pointer :: tbHC,
!!                       eosT_oneVarTablePT  pointer :: tbEntr,
!!                       character             (in)) :: dbl
!!
!! DESCRIPTION
!!
!!  Reads tabulated pressures and internal energies from a SESAME datafile input.
!!  Conditions input tables by removing solid pressures and energies and initializes
!!  a common interpolation grid which overlaps both ion and electron tables at the
!!  lowest admissible temperature. These are passed then to eos_tabEditSesameTables
!!  to execute the interpolation on the Common Grid and calculate the ionization
!!  state of the material. Data returned from eos_tabEditSesameTables are then
!!  passed on to the effective Z, internal energy and pressure data structures
!!  separately for the ions and electrons.
!!
!! NOTE:
!!
!!  No tabulated opacities are available with SESAME as of FLASH 4.7
!!
!! ARGUMENTS
!!
!!  tableName   : the name of the SESAME file
!!  wanted		: inquires which tabulated data structures need to be filled
!!  tbZF        : table data structure where average ionization data will be placed
!!  tbPR        : table data structure where pressure data will be placed
!!  tbEN        : table data structure where internal energy data will be placed
!!  tbHC		: table data structure where specific heat data will be placed ! DEV : Currently not supported !
!!  tbEntr		: table data structure where specific entropy will be placed   ! DEV : Currently not supported !
!!  dbl         : double format used in reading tabulated data. E22.15 for SESAME, E15.8 for FPEOS
!!
!!
!! PATCHED (flashgen): see 'PATCH:' comments. Runtime parameters (declared in the
!! simulation Config by flashgen):
!!   sim_sesNegMode    "strict" : remove every T row up to the highest T with a negative
!!                                P or E at any density (corrected FLASH cut)
!!                     "zero"   : keep all T > 0 rows, set negative P to zero and shift
!!                                E by a constant so it is >= 0 (keeps c_v unchanged)
!!                     "ideal"  : like "zero", but ion (303) pressures are floored at the
!!                                ideal-gas ion pressure rho*R*T/A instead of 0, so the
!!                                sound speed never vanishes (recommended over "zero")
!!                     "flash"  : original FLASH 4.8 behaviour (for comparison)
!!   sim_sesGridPoints  points per axis of the common (rho, T) grid (FLASH: 100)
!! The number format (E15.8 or E22.15) is detected from the file.
!!
!!***
subroutine eos_tabReadSesameTables (tableName,               &
									wanted,                  &
									td,                      &
									tbZF,tbEN,tbPR,tbHC,tbEntr,dbl)

use Eos_data,         ONLY : eos_smallT
use PhysicalConstants_interface, ONLY:  PhysicalConstants_get

use eos_tabData,      ONLY :  eos_useLogTables,           &
							  EOS_TAB_NCOMP,              &
							  EOS_TAB_NALLTAB,            &
							  EOS_TAB_FOR_ION,            &
							  EOS_TAB_FOR_ELE,            &
							  EOS_TAB_FOR_MAT,            &
							  EOS_TABVT_ZF,               &
							  EOS_TABVT_EN,               &
							  EOS_TABVT_PR,               &
							  eosT_tableGroupDescT,       &
                              eos_sesDblFmt,              &
							  eosT_oneVarTablePT
use Driver_interface,  ONLY : Driver_abortFlash
use RuntimeParameters_interface, ONLY : RuntimeParameters_get
use Logfile_interface, ONLY : Logfile_stampMessage

	implicit none

#include "Flash.h"
#include "constants.h"
#include "Eos.h"

	logical, intent (in) :: wanted(EOS_TAB_NCOMP,EOS_TAB_NALLTAB)

	type(eosT_tableGroupDescT),intent(inout) :: td(:)
	type(eosT_oneVarTablePT), pointer, dimension(:) :: tbZF,tbEN,tbPR,tbHC,tbEntr

	character (len=80), intent (in) :: tableName
	character (len=80), intent (in) :: dbl
	character (len=80) :: dummyLine
	character (len=80) :: fmt
	character (len=80) :: firstChar, lastChar
	character (len=80) :: linestring, dummyInt
	character (len=60) :: endofline
	character (len=2)  :: headerEnd

	! PATCH: treatment of negative entries and grid size, from flash.par
	character (len=MAX_STRING_LENGTH) :: sesNegMode
	integer :: sesGridPoints
	character (len=80) :: dblLoc   ! number format actually used (detected from the file)
	logical :: needZFTable
	logical :: needENTables
	logical :: needPRTables
	logical :: fileExists, materialExists, doread
	logical :: reading

	integer :: ntemp, ndens ! members of the 'eost_tablegroupdesct' structure
	integer :: mark, dummy, io_list, stat
	integer :: specie, material, elementZ
	integer :: ion_ntemp, ion_ndens, ele_ntemp, ele_ndens
	integer :: NC, terpol_ndens, terpol_ntemp, nstepsDensity, nstepsTemperature
    integer :: lenWord   ! PATCH: removed unused "count" (it shadowed the COUNT intrinsic)

	real, dimension(:,:), allocatable :: terpol_ipress, terpol_iener, terpol_epress, terpol_eener
	real, dimension(:,:), allocatable :: interpolated_ion_pressures, interpolated_ion_energies
	real, dimension(:,:), allocatable :: interpolated_ele_pressures, interpolated_ele_energies

	real, allocatable :: ion_temperatures(:)
	real, allocatable :: ele_temperatures(:)
	real, allocatable :: ion_densities(:)
	real, allocatable :: ele_densities(:)
	real, allocatable :: ion_pressures(:, :)
	real, allocatable :: ele_pressures(:, :)
	real, allocatable :: ion_energies(:, :)
	real, allocatable :: ele_energies(:, :)
	real, allocatable :: cut_ion_temp(:)
	real, allocatable :: cut_ion_press(:, :)
	real, allocatable :: cut_ion_ener(:, :)
	real, allocatable :: cut_ele_temp(:)
	real, allocatable :: cut_ele_press(:, :)
	real, allocatable :: cut_ele_ener(:, :)
	real, allocatable :: temp_array(:, :)
	real, allocatable :: ion_testarray(:)
	real, allocatable :: ele_testarray(:)
	real, allocatable :: Zion(:,:)
	real, allocatable :: densities(:), temperatures(:)
	real, dimension(:, :), allocatable :: maxpress
	real, dimension(:, :), allocatable :: maxenerg

	integer :: fileUnit
	integer, allocatable :: minpos_p(:), minpos_e(:), newmin(:)
	integer :: step
	integer :: i,j,n,t,d,pd,pt,ilines
	integer :: MATID, TBLID, NWDS
	integer :: LIN, ACT_POS, LOCK1
	integer :: ut_getFreeFileUnit
	integer :: newTemp, lowerTempIndex, startingIndex
	integer :: length, total_length

	real    :: Z, A, RHO0, avo
	real    :: log10DensityStep
	real    :: log10DensityFirst
	real    :: log10TemperatureStep
	real    :: log10TemperatureFirst
	real    :: maxTempStepFactor,maxDensStepFactor
	real    :: minTempStepFactor,minDensStepFactor

    call RuntimeParameters_get("sim_sesNegMode", sesNegMode)
    call RuntimeParameters_get("sim_sesGridPoints", sesGridPoints)
    sesNegMode = adjustl(sesNegMode)
    if (sesNegMode /= "strict" .and. sesNegMode /= "zero" .and. &
        sesNegMode /= "ideal" .and. sesNegMode /= "flash") then
        call Driver_abortFlash('[eos_tabReadSesameTables] ERROR: sim_sesNegMode must be strict, zero, ideal or flash')
    end if
    print '(A,A,A,I5)', ' SESAME: sim_sesNegMode = ', trim(sesNegMode), ', grid points =', sesGridPoints

    dblLoc = dbl
    if (len_trim(dblLoc) == 0) dblLoc = 'E15.8'
    write(dummyLine,'('//trim(dblLoc)//')') 1.0
    lenWord = len(trim(dummyLine))
	inquire (file = tableName , exist = fileExists)

	if (.not.fileExists) then
		call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: no SESAME file found')
	end if

	fileUnit = ut_getFreeFileUnit ()
	open (unit = fileUnit , file = tableName)
	!
	!
	!   ...Read the temperature, density number of entries to construct grids. Abort the calculation,
	!      if any of the grids is not found.
	!
	!
	io_list = 0

	read(fileUnit, *) dummy , MATID , TBLID , NWDS, endofline ! Tables 101, 201, 303 (ions), and 304 (electrons)

	io_list = io_list + 1

	! PATCH: text records (100-series) hold NWDS characters, 80 per line.
	!        The original used mod(NWDS,5), which under-counts e.g. NWDS=165.
	LIN = (NWDS + 79) / 80

	do ilines = 1, LIN
		read(fileUnit, '(A80)')
	end do

	io_list = io_list + ilines

	dummyInt(:) = "-1"

	write(dummyInt, '(I0.4)') MATID

	materialexists = .false.

    ! AR: I'm not sure this makes sense any more. We need to pad the MATID for MATID < 1000
    !     so this seems to force this to always be true?
	if (len(trim(adjustl(dummyInt)))==4) materialExists = .true.

	if (materialExists) then
		print '(A,I4,A)', ' Material ', MATID, ' is compatible with FLASH'
	else
		call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: Check input table type')
	end if

	mark = 0
	reading = .true.
	!
	!
	!   ...Main reading loop.
	!
	!
	! PATCH: 'count' was never incremented, so the guard did nothing.
	do while ( reading )
		if ( ( mark < 3 ) ) then

			read( fileUnit, '(A80)', IOSTAT = stat ) linestring
			io_list = io_list + 1

			if ( ( stat < 0 ).and.( ( mark < 3 ) ) ) then
				reading = .false.
				call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: incomplete SESAME tables')
			end if

            dummyLine =  trim(adjustl(linestring(1:3)))
            if (len(trim(dummyLine)) == 1) then

				read(linestring(4:9), '(I6)') material
				read(linestring(10:15), '(I6)') specie


				if ( material == MATID ) then
					if ( specie > 500 ) then
						print *, 'Warning: No reader for SESAME opacity tables.'
						print *, 'data in table number ', specie, ' will not be parsed.'
					end if
				
					if ( specie == 201 ) then
                        ! PATCH: detect the field width from the first data line. SESAME files
                        !        come as E15.8 (5 x 15 cols + 5 col trailer) or E22.15.
                        read(fileUnit, '(A80)') dummyLine
                        backspace fileUnit
                        if (scan(dummyLine(1:22), 'Ee') > 0 .and. scan(dummyLine(1:22), 'Ee') <= 15) then
                            dblLoc = 'E15.8'
                        else
                            dblLoc = 'E22.15'
                        end if
                        if (trim(dblLoc) /= trim(adjustl(dbl))) then
                            print *, 'SESAME: file uses ', trim(dblLoc), ', overriding format ', trim(dbl)
                        end if
                        write(dummyLine,'('//trim(dblLoc)//')') 1.0
                        lenWord = len(trim(dummyLine))
                        fmt = '(3' // trim(dblLoc) // ',49X)'
						read(fileUnit, fmt) Z, A, RHO0
						elementZ = int(Z)
						mark = mark + 1
					else if ( specie == 303 ) then
						read(linestring(10:15), '(I5)') specie ! i.e. TBLID
						read(linestring(16:21), '(I5)') length ! i.e. NWDS
						call specie_tables(io_list, specie,                 &
										ion_temperatures, ion_densities, &
										ion_pressures, ion_energies,     &
										ion_ndens, ion_ntemp,            &
										cut_ion_temp, cut_ion_press,     &
										cut_ion_ener)
						mark = mark + 1
					else if ( specie == 304 ) then
						read(linestring(10:15), '(I5)') specie
						read(linestring(16:21), '(I5)') length
						call specie_tables(io_list, specie,                 &
										ele_temperatures, ele_densities, &
										ele_pressures, ele_energies,     &
										ele_ndens, ele_ntemp,            &
										cut_ele_temp, cut_ele_press,     &
										cut_ele_ener)
						mark = mark + 1
					end if
				end if
			end if
		else if ( ( mark == 3 ) ) then
			reading = .false.
			print *, 'Process complete!'
			print '(A,I4,A,I2,A,F7.4)', &
			' FLASH Collected ion and electron TEOS data for ', MATID , ' with Z = ', elementZ, ' and A = ', A
		else if ( ( mark > 3 ) ) then
			reading = .false.
			call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: SESAME tables multiply defined')
		end if
	end do
	!
	!
	!   ...Close the SESAME file.
	!
	!
	close (fileUnit)
	!
	!
	!   ...Grid points remain fixed, eases communication of the reader with data structures:
	!      These require an apriori number of points. Usually flexible based on TEOS rho and T
	!      grid, yet SESAME needs to condition the tables in eos_tabEditSesameTables.F90, thus
	!      it streamlines code operation to simply fix it. A 100x100 grid points is DENSER than
	!      most TEOS grid entries. Bi-linear interpolation allows good resolution. No need to
	!      change it. If you want to change it, make sure you change it in the BrowseSesame too.
	!
	!
	! PATCH: 100 points over 10 decades of density give 27% steps around solid density.
	NC = max(10, sesGridPoints)

	terpol_ndens = NC
	terpol_ntemp = NC

	nstepsDensity = terpol_ndens
	nstepsTemperature = terpol_ntemp
	!
	!
	!   ...Set up all arrays needed to process the data in the common interpolation grid
	!
	!
	allocate(terpol_eener(terpol_ndens,terpol_ntemp))
	allocate(terpol_epress(terpol_ndens,terpol_ntemp))
	allocate(terpol_iener(terpol_ndens,terpol_ntemp))
	allocate(terpol_ipress(terpol_ndens,terpol_ntemp))
	allocate(densities(terpol_ndens))
	allocate(temperatures(terpol_ntemp))
	allocate(Zion(terpol_ndens,terpol_ntemp))
	!
	!
	!   ...Edit the tables: interpolate on the common (rho, T) grid of NC x NC size
	!
	!
	call eos_tabEditSesameTables(cut_ion_press, cut_ion_ener, ion_densities, cut_ion_temp, ion_ndens, ion_ntemp, &
								 cut_ele_press, cut_ele_ener, ele_densities, cut_ele_temp, ele_ndens, ele_ntemp, &
								 terpol_ipress, terpol_iener, terpol_epress, terpol_eener, terpol_ndens, &
								 terpol_ntemp, Z, A, Zion, densities, temperatures)
	!
	!
	!   ...Convert mass density to ion number density for FLASH
	!
	!
	call PhysicalConstants_get("Avogadro", avo)

	do i=1, terpol_ndens
		densities(i) = densities(i) * avo / A
	enddo
	!
	!
	!   ...Specify which tabular data structures in FLASH will be filled in with data
	!      and read in the data.
	!
	!
	needZFTable = wanted(EOS_TAB_FOR_ELE,EOS_TABVT_ZF)
	needENTables = ANY(wanted(EOS_TAB_FOR_ION:EOS_TAB_FOR_ELE,EOS_TABVT_EN))
	needPRTables = ANY(wanted(EOS_TAB_FOR_ION:EOS_TAB_FOR_ELE,EOS_TABVT_PR))
	!
	!
	!   ...Establish the temperature and density grid for the average ionization (if needed)
	!      and read in the data.
	!
	!
	if (needZFTable) then

		td(EOS_TABVT_ZF)%ntemp = nstepsTemperature
		td(EOS_TABVT_ZF)%ndens = nstepsDensity

		if (.NOT.associated(td(EOS_TABVT_ZF)%Temperatures)) then
			allocate(td(EOS_TABVT_ZF)%Temperatures(nstepsTemperature)) 
		end if

		if (.NOT.associated(td(EOS_TABVT_ZF)%Densities)) then
			allocate(td(EOS_TABVT_ZF)%Densities(nstepsDensity))
		end if

		do step = 1,nstepsDensity
			td(EOS_TABVT_ZF)%Densities(step) = densities(step)
		end do

		do step = 1,nstepsTemperature
			td(EOS_TABVT_ZF)%Temperatures(step) = temperatures(step)
		end do

		allocate(tbZF(EOS_TAB_FOR_ELE)%table(nstepsTemperature,nstepsDensity))

		Zion = transpose(Zion)

		do t = 1, nstepsTemperature
			do d = 1, nstepsDensity
				tbZF(EOS_TAB_FOR_ELE)%table(t,d) = Zion(t, d)
			end do
		end do

		if (td(EOS_TABVT_ZF)%isLog) then
			td(EOS_TABVT_ZF)%Densities(1:nstepsDensity)=log10(td(EOS_TABVT_ZF)%Densities(1:nstepsDensity))
			td(EOS_TABVT_ZF)%Temperatures(1:nstepsTemperature)=log10(td(EOS_TABVT_ZF)%Temperatures(1:nstepsTemperature))
			tbZF(EOS_TAB_FOR_ELE)%isLogData = .false.
		end if

		if (tbZF(EOS_TAB_FOR_ELE)%isLogData) then
			tbZF(EOS_TAB_FOR_ELE)%table(1:nstepsTemperature,1:nstepsDensity) = &
			log10(tbZF(EOS_TAB_FOR_ELE)%table(1:nstepsTemperature,1:nstepsDensity))
		end if

	end if
	!
	!
	!   ...Establish the temperature and density grid for pressures (if needed)
	!      and pass in the data to the code's data structures.
	!
	!
	if (needPRTables) then

		td(EOS_TABVT_PR)%ntemp = nstepsTemperature
		td(EOS_TABVT_PR)%ndens = nstepsDensity

		if (.NOT.associated(td(EOS_TABVT_PR)%Temperatures)) then
			allocate(td(EOS_TABVT_PR)%Temperatures(nstepsTemperature)) 
		end if

		if (.NOT.associated(td(EOS_TABVT_PR)%Densities)) then
			allocate(td(EOS_TABVT_PR)%Densities(nstepsDensity))
		end if

		do step = 1,nstepsDensity
			td(EOS_TABVT_PR)%Densities(step) = densities(step)
		end do

		do step = 1,nstepsTemperature
			td(EOS_TABVT_PR)%Temperatures(step) = temperatures(step)
		end do

		if (td(EOS_TABVT_PR)%isLog) then
			td(EOS_TABVT_PR)%Densities(1:nstepsDensity)=log10(td(EOS_TABVT_PR)%Densities(1:nstepsDensity))
			td(EOS_TABVT_PR)%Temperatures(1:nstepsTemperature)=log10(td(EOS_TABVT_PR)%Temperatures (1:nstepsTemperature))
			do n = 1,EOS_TAB_NCOMP
				if (wanted(n,EOS_TABVT_PR)) tbPR(n)%isLogData = .false.
			end do
		end if

		do n = EOS_TAB_FOR_ION,EOS_TAB_FOR_ION+1
			allocate(tbPR(n)%table(nstepsTemperature,nstepsDensity))
		enddo

		allocate(interpolated_ion_pressures(nstepsTemperature,nstepsDensity))
		allocate(interpolated_ele_pressures(nstepsTemperature,nstepsDensity))

		do t = 1, nstepsTemperature
			do d = 1, nstepsDensity
				tbPR(EOS_TAB_FOR_ION)%table(t,d) = terpol_ipress(d,t)
			end do
		end do

		do t = 1, nstepsTemperature
			do d = 1, nstepsDensity
				tbPR(EOS_TAB_FOR_ELE)%table(t,d) = terpol_epress(d,t)
			end do
		end do

		do n = EOS_TAB_FOR_ION,EOS_TAB_FOR_ION+1
			if (tbPR(n)%isLogData) then
				tbPR(n)%table(1:nstepsTemperature,1:nstepsDensity) = &
				log10(tbPR(n)%table(1:nstepsTemperature,1:nstepsDensity))
			end if
		enddo

	end if
	!
	!
	!   ...Establish the temperature and density grid for the internal energy (if needed)
	!      and pass in the data to the code's data structures.
	!
	!
	if (needENTables) then

		td(EOS_TABVT_EN)%ntemp = nstepsTemperature
		td(EOS_TABVT_EN)%ndens = nstepsDensity

		if (.NOT.associated(td(EOS_TABVT_EN)%Temperatures)) then
			allocate(td(EOS_TABVT_EN)%Temperatures(nstepsTemperature)) 
		end if

		if (.NOT.associated(td(EOS_TABVT_EN)%Densities)) then
			allocate(td(EOS_TABVT_EN)%Densities(nstepsDensity))
		end if

		do step = 1,nstepsDensity
			td(EOS_TABVT_EN)%Densities(step) = densities(step)
		end do

		do step = 1,nstepsTemperature
			td(EOS_TABVT_EN)%Temperatures(step) = temperatures(step)
		end do

		if (td(EOS_TABVT_EN)%isLog) then
			td(EOS_TABVT_EN)%Densities(1:nstepsDensity)=log10(td(EOS_TABVT_EN)%Densities(1:nstepsDensity))
			td(EOS_TABVT_EN)%Temperatures(1:nstepsTemperature)=log10(td(EOS_TABVT_EN)%Temperatures(1:nstepsTemperature))
			do n = 1,EOS_TAB_NCOMP
				if (wanted(n,EOS_TABVT_EN)) tbEN(n)%isLogData = .false.
			end do
		end if

		do n = EOS_TAB_FOR_ION,EOS_TAB_FOR_ION+1
			allocate(tbEN(n)%table(nstepsTemperature,nstepsDensity))
		enddo

		allocate(interpolated_ion_energies(nstepsTemperature,nstepsDensity))
		allocate(interpolated_ele_energies(nstepsTemperature,nstepsDensity))

		do t = 1, nstepsTemperature
			do d = 1, nstepsDensity
				tbEN(EOS_TAB_FOR_ION)%table(t,d)  = terpol_iener(d,t)
			end do
		end do

		do t = 1, nstepsTemperature
			do d = 1, nstepsDensity
				tbEN(EOS_TAB_FOR_ELE)%table(t,d)  = terpol_eener(d,t)
			end do
		end do

		do n = EOS_TAB_FOR_ION,EOS_TAB_FOR_ION+1
			if (tbEN(n)%isLogData) then
				tbEN(n)%table(1:nstepsTemperature,1:nstepsDensity) = &
				log10(tbEN(n)%table(1:nstepsTemperature,1:nstepsDensity))
			end if
		enddo

	end if
	!
	!
	!   ...Ready! 
	!
	!
	return

	! *******************************************************************

	contains

		subroutine specie_tables(io_list, specie, &
								specie_temperatures, specie_densities, &
								specie_pressures, specie_energies, &
								specie_ndens, specie_ntemp, &
								sanitized_specie_T, sanitized_specie_P, &
								sanitized_specie_E)

		!***** Accesses the relevant table entries
		! This will store the pressures and energies for 303 and 304
		! Parameters:
		! -----------
		!     - io_list      : int, the number of the table the reader accesses
		!     - specie       : int, the TBLID (either 303 or 304)
		!     - specie_temperatures : 1D array of the temperature points in 303 or 304
		!     - specie_densities    : 1D array of the density points in 303 or 304
		!     - specie_pressures    : 2D array containing specie pressure entries (read in)
		!     - specie_energies     : 2D array containing specie energy entries (read in)
		!     - specie_ndens        : int, # of density points in 303 or 304
		!     - specie_ntemp        : int, # of temperature points in 303 or 304
		! Returns (to top-level subroutine, taken from "cutTables"):
		!     - sanitized_specie_T  : 1D array containing temperatures for non-solid entries
		!	  - sanitized_specie_P  : 2D array containing pressures for non-solid entries
		!     - sanitized_specie_E  : 2D array containing energies for non-solid entries
		! -----------
		!*****

		implicit none

		integer :: specie, specie_ntemp, specie_ndens
		integer :: current_position, total_length
		integer :: lowerTempIndex, io_list, ntempRead
		character (len = 200) :: logMsg
		character (len = 26) :: filename_original
		character (len = 33) :: dE_over_dT_original
		character (len = 34) :: dE_over_dT_sanitized
		real :: density_steps, temperature_steps
		real :: GPA_TO_ERGCC, MJKG_TO_ERGG, MJKG_TO_ERGCC
		real, dimension  (:), allocatable, intent(OUT) :: specie_temperatures
		real, dimension  (:), allocatable, intent(OUT) :: specie_densities
		real, dimension(:,:), allocatable, intent(OUT) :: specie_pressures
		real, dimension(:,:), allocatable, intent(OUT) :: specie_energies
		real, dimension(:), allocatable, intent(OUT) :: sanitized_specie_T
		real, dimension(:,:), allocatable, intent(OUT) :: sanitized_specie_P
		real, dimension(:,:), allocatable, intent(OUT) :: sanitized_specie_E
		real, dimension  (:), allocatable :: specie_testarray

            fmt = '(2' // trim(dblLoc) // ')'
			read(fileUnit, fmt) density_steps , temperature_steps
			io_list = io_list + 1

			specie_ntemp = int(temperature_steps)
			specie_ndens = int(density_steps)

			if (specie_ntemp <= 0) then
				call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: no SESAME temperature grid found')
			end if

			if (specie_ndens <= 0) then
				call Driver_abortFlash ('[eos_tabReadSesameTables] ERROR: no SESAME density grid found')
			end if

			total_length = specie_ndens + specie_ntemp + 2 * (specie_ndens*specie_ntemp)
			! The total length of 1D array for entire specie table.

			allocate(specie_testarray(total_length))
			backspace fileUnit	! go back one line to reread the first denisity values. 

            write(dummyLine,'(I2)') 2*lenWord
            fmt = '('// trim(dummyLine) //'X,3' // trim(dblLoc) // ',5X)'
			read(fileUnit, fmt) (specie_testarray(d), d=1,3)
            fmt = '(5' // trim(dblLoc) // ',5X)'
			read(fileUnit, fmt) (specie_testarray(d), d=4,total_length)

			allocate(specie_temperatures(specie_ntemp))
			allocate(specie_densities(specie_ndens))
			allocate(specie_pressures(specie_ndens,specie_ntemp))
			allocate(specie_energies(specie_ndens,specie_ntemp))

			! Convert GPa to Ergs/cc:
			GPA_TO_ERGCC = 1.0e+10

			! Convert MJ/kg to Ergs/g:
			MJKG_TO_ERGG = 1.0e+10

			! Convert MJ/kg to Ergs/cc:
			MJKG_TO_ERGCC = 1.0e+10

			specie_densities(1:specie_ndens) = specie_testarray(1:specie_ndens)
			current_position = specie_ndens
			specie_temperatures(1:specie_ntemp) = specie_testarray(current_position+1:current_position+specie_ntemp)
			current_position = current_position + specie_ntemp

			d = current_position
			t = current_position + (specie_ndens * specie_ntemp)

			do j = 1, specie_ntemp
				do i = 1, specie_ndens
					d = d + 1
					t = t + 1
					specie_pressures(i,j) = specie_testarray(d) * GPA_TO_ERGCC
					specie_energies(i,j) = specie_testarray(t) * MJKG_TO_ERGCC
				end do
			end do


			! PATCH: the original negativeCheck/cutTables pair removed whole temperature
			!        rows below the first negative value found when scanning from the
			!        highest density down. For Al 3717 this cut the 303 table at 580 K
			!        (removing room temperature) while negative pressures remained up to
			!        5372 K at rho ~ 0.8-0.95 g/cc. sanitizeTables keeps every T > 0 row,
			!        floors negative (tension) pressures and shifts energies positive.
			ntempRead = specie_ntemp
			select case (trim(sesNegMode))
			case ("flash")
				lowerTempIndex = negativeCheck(specie_pressures, specie_energies, specie_ndens, specie_ntemp, .false.)
				call cutTables(specie, specie_pressures, specie_energies, specie_temperatures, &
							   specie_densities, specie_ndens, specie_ntemp, lowerTempIndex,   &
							   sanitized_specie_T, sanitized_specie_P, sanitized_specie_E)
			case ("strict")
				lowerTempIndex = negativeCheck(specie_pressures, specie_energies, specie_ndens, specie_ntemp, .true.)
				! also drop T <= 0 rows (304 starts with an all-zero T = 0 row)
				lowerTempIndex = max(lowerTempIndex, count(specie_temperatures(1:specie_ntemp) <= 0.0))
				if (lowerTempIndex == 0) lowerTempIndex = -1
				call cutTables(specie, specie_pressures, specie_energies, specie_temperatures, &
							   specie_densities, specie_ndens, specie_ntemp, lowerTempIndex,   &
							   sanitized_specie_T, sanitized_specie_P, sanitized_specie_E)
			case default   ! "zero" or "ideal"
				call sanitizeTables(specie, specie_pressures, specie_energies, specie_temperatures, &
							   specie_densities, specie_ndens, specie_ntemp,   &
							   sanitized_specie_T, sanitized_specie_P, sanitized_specie_E)
			end select

			! PATCH: record where the table starts in the FLASH log file (.log),
			!        e.g. the cut temperature of the "strict" mode
			write(logMsg, '(A,I6,A,I3,A,A,A,ES11.4,A,ES11.4,A,I3,A,I3,A)') &
				'[SESAME] material ', MATID, ' table ', specie, ' mode ', trim(sesNegMode), &
				': T_min = ', sanitized_specie_T(1), ' K = ', sanitized_specie_T(1)/11604.518, &
				' eV (', ntempRead - specie_ntemp, ' of ', ntempRead, ' T rows removed)'
			call Logfile_stampMessage(trim(logMsg))
			print '(A)', ' '//trim(logMsg)

			deallocate(specie_testarray)

		end subroutine specie_tables

	integer function negativeCheck(pressures, energies, ndens, ntemp, strict) result (lowerTempIndex)

		!***** Negative evaluation
		! This will identify solid matter entries in the 303 and 304 tables
		! Parameters:
		! -----------
		!     - pressures    : int, # of Common Grid's temperature points
		!     - energies     : int, # of temperature points in 303 or 304
		!     - ndens        : int, # of density points in 303 or 304
		!     - ntemp        : int, # of temperature points in 303 or 304
		! Returns:
		!     - lowerTempIndex : int, first point where the material is no longer solid
		! -----------
		!*****

		implicit none

		integer, intent (in) :: ndens, ntemp
		real, dimension(ndens,ntemp), intent (in) :: pressures, energies
		logical, intent (in) :: strict

		integer :: t, d, newTemp, startingIndex
		integer :: tempPresIndex, tempEnerIndex ! Temporary arrays used for comparison
		logical :: pressureCheck, energyCheck

			!	PATCH: corrected search. The original stopped at the first negative value
			!	found scanning down from the highest density, so it returned the highest T
			!	with P<0 in THAT density row only (Al 3717: index 3 = 580 K, while P<0
			!	exists up to index 19 = 5372 K at lower density). Now the highest T index
			!	with a negative P (or E) at any density is returned, so after cutTables
			!	no negative entry is left. Rows with T <= 0 (all-zero 304 row) are not
			!	cut here; the common grid starts at the larger of the ion/electron T_min.

			tempPresIndex  = -1
			tempEnerIndex  = -1
			pressureCheck  = .false.
			energyCheck    = .false.

			if (.not. strict) then
				! original FLASH 4.8 search, kept for comparison (sim_sesNegMode = "flash")
				do d = ndens, 1, -1
					do t = ntemp, 1, -1
						if ( ( pressures(d,t) < 0 ).and.( .not. pressureCheck ) ) then
							pressureCheck = .true.
							tempPresIndex = t
						end if
						if ( ( energies(d,t) < 0 ).and.( .not. energyCheck ) ) then
							energyCheck = .true.
							tempEnerIndex = t
						end if
					end do
				end do
				lowerTempIndex = max( -1, tempPresIndex, tempEnerIndex )
				return
			end if

			do t = 1, ntemp
				if ( any( pressures(1:ndens,t) < 0 ) ) tempPresIndex = t
				if ( any( energies(1:ndens,t)  < 0 ) ) tempEnerIndex = t
			end do
			if (max(tempPresIndex, tempEnerIndex) >= ntemp) then
				call Driver_abortFlash('[eos_tabReadSesameTables] ERROR: negative entries up to the last temperature; cannot cut')
			end if

			if (tempPresIndex > 0) print '(A,I4)', ' Highest T index with negative P:', tempPresIndex
			if (tempEnerIndex > 0) print '(A,I4)', ' Highest T index with negative E:', tempEnerIndex

			lowerTempIndex = max( -1, tempPresIndex, tempEnerIndex )

	end function negativeCheck

	subroutine cutTables(specie, pressures, energies, temperatures, &
						 densities, ndens, ntemp, lowerTempIndex,   &
						 sanitized_T, sanitized_P, sanitized_E)

	!***** Cuts tables
	! This will be trimming the relevant (303-ion, 304-electron) tables
	! Parameters:
	! -----------
	!     - specie       : int, the TBLID (either 303 or 304)
	!     - pressures    : int, # of Common Grid's temperature points
	!     - energies     : int, # of temperature points in 303 or 304
	!     - temperatures : 1D array of the temperature points in 303 or 304
	!     - densities    : 1D array of the density points in 303 or 304
	!     - ndens        : int, # of density points in 303 or 304
	!     - ntemp        : int, # of temperature points in 303 or 304
	!     - lowerTempIndex : int, first point where the material is no longer solid
	! Returns (to "specie_table" subroutine):
	!     - sanitized_T  : 1D array containing temperatures for non-solid entries
	!	  - sanitized_P  : 2D array containing pressures for non-solid entries
	!     - sanitized_E  : 2D array containing energies for non-solid entries
	! -----------
	!*****

	implicit none

	integer, intent (IN) :: ndens, lowerTempIndex
	integer, intent (inout) :: ntemp
	character (len = 27) :: filename_sanitized
	real, dimension(ntemp), intent (IN) :: temperatures
	real, dimension  (ndens), intent(IN) :: densities
	real, dimension(ndens,ntemp), intent (IN) :: pressures, energies
	real, dimension(:), allocatable, intent (OUT) :: sanitized_T
	real, dimension(:,:), allocatable, intent (OUT) :: sanitized_P, sanitized_E
	integer :: specie, newTemp, startingIndex, i, j, k
	real, allocatable :: temp_array(:, :)

		if (lowerTempIndex .NE. -1) then

			newTemp = ntemp - lowerTempIndex  ! Size of *new* ntemp; returned in place of ntemp.
			startingIndex = lowerTempIndex + 1

			allocate(sanitized_T(newTemp))
			allocate(sanitized_P(ndens,newTemp))
			allocate(sanitized_E(ndens,newTemp))

			! Currently cutting both the pressure & energy matrices, as well as the temperature array.

			sanitized_T(1:newTemp) = temperatures(startingIndex:ntemp)
			sanitized_P(1:ndens, 1:newTemp) = pressures(1:ndens, startingIndex:ntemp)
			sanitized_E(1:ndens, 1:newTemp) = energies(1:ndens, startingIndex:ntemp)

			ntemp = newTemp

			! end of trimming tables

			print '(A,I3,A,I4,A,F15.0,A)', &
			' Initializing FLASH using ', specie, &
			' minimum temperature at entry point:', startingIndex, &
			' and T_min =', sanitized_T(1), ' K'

		else

			startingIndex = 0

			allocate(sanitized_T(ntemp))
			allocate(sanitized_P(ndens,ntemp))
			allocate(sanitized_E(ndens,ntemp))

			sanitized_T(1:ntemp) = temperatures(1:ntemp)
			sanitized_P(1:ndens, 1:ntemp) = pressures(1:ndens, 1:ntemp)
			sanitized_E(1:ndens, 1:ntemp) = energies(1:ndens, 1:ntemp)

			print '(A,I3,A)', ' Table ', specie, ' contains no solid matter entries'

		end if

	end subroutine cutTables

	subroutine sanitizeTables(specie, pressures, energies, temperatures, &
						 densities, ndens, ntemp, sanitized_T, sanitized_P, sanitized_E)

	!***** PATCH: replacement for negativeCheck + cutTables
	! - drops only temperature rows with T <= 0 (SESAME starts at T = 0 K)
	! - floors negative pressures (tension / van der Waals region of the cold curve)
	!   at pFloor; FLASH hydro has no material strength, so tension is unphysical here
	!   "zero" : pFloor = 0
	!   "ideal": pFloor = rho*R*T/A for the ion table 303 (0 for 304). With P = 0 over
	!            a whole (rho, T) region the sound speed vanishes there and the hydro
	!            produces NaN states (seen as Newton-Raphson failures in the EOS).
	! - shifts the energy table by a constant so that all entries are >= 0. Clipping
	!   E at 0 instead (first version of "zero") flattens E(T) and makes c_v jump.
	!   (only energy differences matter physically)
	! - enforces strictly increasing E(T) at fixed density, needed for the T(E) inversion
	!*****

	implicit none

	integer, intent (IN) :: specie, ndens
	integer, intent (inout) :: ntemp
	real, dimension(ntemp), intent (IN) :: temperatures
	real, dimension(ndens), intent (IN) :: densities     ! g/cc
	real, dimension(ndens,ntemp), intent (IN) :: pressures, energies
	real, dimension(:), allocatable, intent (OUT) :: sanitized_T
	real, dimension(:,:), allocatable, intent (OUT) :: sanitized_P, sanitized_E

	real, parameter :: eStep  = 1.0      ! erg/g : minimum increase of E between T rows
	real, parameter :: RGAS   = 8.314462618e7   ! erg/(mol K)
	integer :: startingIndex, newTemp, i, j, nFloored
	real :: eShift, pFloor
	logical :: idealFloor

		startingIndex = 1
		do while (startingIndex < ntemp .and. temperatures(startingIndex) <= 0.0)
			startingIndex = startingIndex + 1
		end do
		newTemp = ntemp - startingIndex + 1

		allocate(sanitized_T(newTemp))
		allocate(sanitized_P(ndens,newTemp))
		allocate(sanitized_E(ndens,newTemp))

		sanitized_T(1:newTemp)          = temperatures(startingIndex:ntemp)
		sanitized_P(1:ndens, 1:newTemp) = pressures(1:ndens, startingIndex:ntemp)
		sanitized_E(1:ndens, 1:newTemp) = energies(1:ndens, startingIndex:ntemp)
		ntemp = newTemp

		idealFloor = (trim(sesNegMode) == "ideal" .and. specie == 303 .and. A > 0.0)
		nFloored = 0
		do j = 1, newTemp
			do i = 1, ndens
				pFloor = 0.0
				if (idealFloor) pFloor = densities(i) * RGAS * sanitized_T(j) / A
				if (sanitized_P(i,j) < pFloor) then
					sanitized_P(i,j) = pFloor
					nFloored = nFloored + 1
				end if
			end do
		end do

		eShift = max(0.0, -minval(sanitized_E))
		sanitized_E = sanitized_E + eShift

		do i = 1, ndens
			do j = 2, newTemp
				sanitized_E(i,j) = max(sanitized_E(i,j), sanitized_E(i,j-1)*(1.0+1.0e-8) + eStep)
			end do
		end do

		print '(A,I3,A,I3,A,ES12.5,A)', ' Table ', specie, ': kept ', newTemp, &
			' temperatures, T_min =', sanitized_T(1), ' K'
		if (idealFloor) then
			print '(A,I3,A,I7,A)', ' Table ', specie, ': ', nFloored, &
				' pressures raised to the ideal-gas ion pressure'
		else
			print '(A,I3,A,I7,A)', ' Table ', specie, ': ', nFloored, &
				' negative pressures set to zero'
		end if
		print '(A,I3,A,ES12.5,A)', ' Table ', specie, ': energies shifted by', eShift, ' erg/g'

	end subroutine sanitizeTables

end subroutine eos_tabReadSesameTables
